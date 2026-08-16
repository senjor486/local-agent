from __future__ import annotations

import argparse
import select
import socket
import socketserver
import sys
from contextlib import suppress


BUFFER_SIZE = 64 * 1024
DEFAULT_TIMEOUT = 30


class ConnectProxyHandler(socketserver.BaseRequestHandler):
    timeout = DEFAULT_TIMEOUT

    def handle(self) -> None:
        self.request.settimeout(self.timeout)
        try:
            request_line = self._read_line()
            if not request_line:
                return
            parts = request_line.split()
            if len(parts) < 3 or parts[0].upper() != "CONNECT":
                self._send_error(405, "Only CONNECT is supported")
                return

            host, port = self._parse_target(parts[1])
            self._drain_headers()
            upstream = socket.create_connection((host, port), timeout=self.timeout)
        except Exception as exc:
            with suppress(Exception):
                self._send_error(502, f"Bad Gateway: {exc}")
            return

        with upstream:
            upstream.settimeout(self.timeout)
            self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self._tunnel(self.request, upstream)

    def _read_line(self) -> str:
        data = bytearray()
        while not data.endswith(b"\r\n"):
            chunk = self.request.recv(1)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > 8192:
                raise ValueError("request line too long")
        return data.decode("iso-8859-1", errors="replace").strip()

    def _drain_headers(self) -> None:
        while True:
            line = self._read_line()
            if not line:
                return

    @staticmethod
    def _parse_target(target: str) -> tuple[str, int]:
        if ":" not in target:
            return target, 443
        host, raw_port = target.rsplit(":", 1)
        return host.strip("[]"), int(raw_port)

    def _send_error(self, status: int, message: str) -> None:
        body = message.encode("utf-8", errors="replace")
        response = (
            f"HTTP/1.1 {status} {message}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii", errors="replace") + body
        self.request.sendall(response)

    def _tunnel(self, client: socket.socket, upstream: socket.socket) -> None:
        sockets = [client, upstream]
        while True:
            readable, _, errored = select.select(sockets, [], sockets, self.timeout)
            if errored or not readable:
                return
            for source in readable:
                data = source.recv(BUFFER_SIZE)
                if not data:
                    return
                target = upstream if source is client else client
                target.sendall(data)


class ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    parser = argparse.ArgumentParser(description="Minimal host-side HTTP CONNECT proxy.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18080)
    args = parser.parse_args()

    with ThreadingTCPServer((args.host, args.port), ConnectProxyHandler) as server:
        print(f"CONNECT proxy listening on {args.host}:{args.port}", flush=True)
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
