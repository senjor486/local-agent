from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any


def request_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    payload: dict[str, Any] | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    body = json.dumps(payload or {}).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {url} -> HTTP {exc.code}: {detail}") from exc
    return json.loads(raw or "{}")


def stream_sse(
    url: str,
    *,
    token: str,
    timeout_seconds: int,
) -> list[dict[str, Any]]:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    events: list[dict[str, Any]] = []
    deadline = time.time() + timeout_seconds
    current_event = "message"
    data_lines: list[str] = []
    with urllib.request.urlopen(request, timeout=timeout_seconds + 5) as response:
        while time.time() < deadline:
            raw_line = response.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                if data_lines:
                    raw_data = "\n".join(data_lines)
                    try:
                        data = json.loads(raw_data)
                    except json.JSONDecodeError:
                        data = raw_data
                    event = {"event": current_event, "data": data}
                    events.append(event)
                    if current_event in {"done", "error", "task:cancelled"}:
                        return events
                current_event = "message"
                data_lines = []
                continue
            if line.startswith("event:"):
                current_event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description="LocalAgent end-to-end smoke test.")
    parser.add_argument("--base-url", default=os.getenv("LOCALAGENT_BASE_URL", "http://127.0.0.1:8001"))
    parser.add_argument("--username", default=os.getenv("LOCALAGENT_TEST_USERNAME", "demo"))
    parser.add_argument("--password", default=os.getenv("LOCALAGENT_TEST_PASSWORD", "demo12345"))
    parser.add_argument("--agent", default=os.getenv("LOCALAGENT_TEST_AGENT", "fast"))
    parser.add_argument("--message", default=os.getenv("LOCALAGENT_TEST_MESSAGE", "用一句中文回复：smoke test ok"))
    parser.add_argument("--timeout", type=int, default=int(os.getenv("LOCALAGENT_TEST_TIMEOUT", "90")))
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    checks: list[tuple[str, bool, str]] = []

    try:
        health = request_json("GET", f"{base}/api/health")
        checks.append(("health", health.get("status") == "ok", json.dumps(health, ensure_ascii=False)))

        login = request_json(
            "POST",
            f"{base}/api/auth/login",
            payload={"username": args.username, "password": args.password},
        )
        token = login.get("access_token")
        checks.append(("login", bool(token), f"user={login.get('user', {}).get('username')}"))
        if not token:
            raise RuntimeError("login did not return access_token")

        me = request_json("GET", f"{base}/api/auth/me", token=token)
        checks.append(("auth/me", bool(me.get("id") or me.get("username")), json.dumps(me, ensure_ascii=False)))

        started = request_json(
            "POST",
            f"{base}/api/chat/stream",
            token=token,
            payload={"agent_id": args.agent, "message": args.message},
        )
        session_id = started.get("session_id")
        run_id = started.get("run_id")
        checks.append(("chat/start", bool(session_id and run_id), json.dumps(started, ensure_ascii=False)))
        if not session_id or not run_id:
            raise RuntimeError("chat start did not return session_id/run_id")

        events = stream_sse(
            f"{base}/api/chat/sessions/{session_id}/stream?run_id={run_id}",
            token=token,
            timeout_seconds=args.timeout,
        )
        terminal = next((item for item in events if item["event"] in {"done", "error", "task:cancelled"}), None)
        chunks = [item for item in events if item["event"] == "message:chunk"]
        checks.append(("sse/events", bool(events), f"{len(events)} events"))
        checks.append(("sse/chunks", bool(chunks), f"{len(chunks)} chunks"))
        checks.append(("sse/terminal", bool(terminal), json.dumps(terminal, ensure_ascii=False)[:800]))

        status = request_json(
            "GET",
            f"{base}/api/chat/sessions/{session_id}/status?run_id={run_id}",
            token=token,
        )
        checks.append(("run/status", status.get("status") in {"completed", "failed", "cancelled"}, json.dumps(status, ensure_ascii=False)))

        runtime = request_json("GET", f"{base}/api/chat/runs/{run_id}/runtime", token=token)
        checks.append(("run/runtime", bool(runtime), json.dumps(runtime, ensure_ascii=False)[:800]))
    except Exception as exc:
        checks.append(("exception", False, str(exc)))

    failed = False
    for name, ok, detail in checks:
        marker = "PASS" if ok else "FAIL"
        print(f"[{marker}] {name}: {detail}")
        failed = failed or not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
