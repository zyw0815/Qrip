"""Drive the private development API without putting tokens in shell arguments."""

import argparse
import json
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("connection_file", type=Path)
    parser.add_argument("action", choices=("status", "resolve", "inspect", "download", "close"))
    parser.add_argument("--url")
    parser.add_argument("--codec", choices=("alac", "alac-lossless", "alac-hires"), default="alac")
    parser.add_argument("--timeout", type=float, default=900)
    args = parser.parse_args()
    connection = json.loads(args.connection_file.read_text())
    base = connection["api_url"]
    parsed = urlsplit(base)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username or parsed.password:
        parser.error("The development API must use IPv4 loopback HTTP")
    if args.action in ("resolve", "inspect", "download") and not args.url:
        parser.error("--url is required for resolve/download")

    def request(path, payload=None):
        req = Request(base + path, data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Authorization": f"Bearer {connection['api_token']}", "Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=90) as response:
                return json.load(response)
        except HTTPError as error:
            with error:
                print(json.dumps({"http_status": error.code, "error": json.load(error)}, ensure_ascii=False), flush=True)
            raise SystemExit(1) from None

    if args.action == "status":
        result = request("/apple/status")
    elif args.action == "close":
        result = request("/apple/session/close", {})
    elif args.action == "resolve":
        result = request("/apple/resolve", {"url": args.url})
    elif args.action == "inspect":
        result = request("/apple/inspect", {"url": args.url, "codec": args.codec})
    else:
        task = request("/apple/downloads", {"url": args.url, "codec": args.codec})
        task_id = task["task_id"]
        deadline = time.monotonic() + args.timeout
        previous = None
        try:
            while True:
                result = request(f"/apple/downloads/{task_id}")
                state = (result["status"], result["phase"])
                if state != previous:
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                    previous = state
                if result["status"] in {"completed", "failed", "cancelled"}:
                    raise SystemExit(0 if result["status"] == "completed" else 1)
                if time.monotonic() >= deadline:
                    print(json.dumps(request(f"/apple/downloads/{task_id}/cancel", {}), ensure_ascii=False), flush=True)
                    raise SystemExit(1)
                time.sleep(1)
        except KeyboardInterrupt:
            request(f"/apple/downloads/{task_id}/cancel", {})
            raise SystemExit(130) from None
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
