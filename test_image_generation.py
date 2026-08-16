from __future__ import annotations

import base64
import os
from pathlib import Path

import requests
from dotenv import load_dotenv


def main() -> None:
    load_dotenv()

    api_key = os.getenv("IMAGE_GENERATION_API_KEY", "").strip()
    base_url = os.getenv("IMAGE_GENERATION_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("IMAGE_GENERATION_MODEL", "gpt-image-2").strip()
    timeout = int(os.getenv("IMAGE_GENERATION_TIMEOUT", "600"))

    if not api_key:
        raise RuntimeError("IMAGE_GENERATION_API_KEY is empty. Fill it in .env first.")

    payload = {
        "model": model,
        "prompt": "A warm vintage film still of a quiet 1970s study room, cinematic amber light, no text.",
        "size": "1024x1024",
        "quality": "auto",
        "n": 1,
    }

    response = requests.post(
        f"{base_url}/images/generations",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )

    print("status_code:", response.status_code)
    print("content_type:", response.headers.get("content-type"))

    try:
        data = response.json()
    except Exception:
        print(response.text[:2000])
        response.raise_for_status()
        return

    if response.status_code >= 400:
        print(data)
        response.raise_for_status()

    item = (data.get("data") or [{}])[0]
    output_dir = Path("image_generation_test_output")
    output_dir.mkdir(exist_ok=True)

    if item.get("b64_json"):
        image_path = output_dir / "gpt-image-2-test.png"
        image_path.write_bytes(base64.b64decode(item["b64_json"]))
        print("saved:", image_path.resolve())
        return

    if item.get("url"):
        print("image_url:", item["url"])
        return

    print("No b64_json or url in response:")
    print(data)


if __name__ == "__main__":
    main()
