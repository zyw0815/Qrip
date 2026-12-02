"""Launch the optional backend with a private local connection file (#100)."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import tempfile

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

import uvicorn
from apple_music_api import create_app
from apple_music import AppleMusicBackend


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--output", type=Path, default=Path.home() / "Music/Qrip/Apple Music")
    parser.add_argument("--wrapper-url", default="http://127.0.0.1:8080")
    parser.add_argument("--connection-file", type=Path)
    parser.add_argument("--probe-alac", type=Path, help="Remux a local fixture and inspect the native result, then exit")
    parser.add_argument("--probe-drm", action="store_true", help="Initialize the bundled local CDM without account/network access")
    args = parser.parse_args()
    if args.probe_drm:
        from types import SimpleNamespace
        from uuid import UUID
        from gamdl.drm import Drm
        from pywidevine import PSSH
        async def probe():
            cdm = await Drm.from_widevine(SimpleNamespace())._get_cdm()
            session = cdm.open()
            try:
                challenge = cdm.get_license_challenge(session,
                    PSSH.new(system_id=PSSH.SystemId.Widevine, key_ids=[UUID(int=1)]))
                print(json.dumps({"local_drm_probe": True, "security_level": cdm.security_level,
                                  "challenge_created": bool(challenge)}))
            finally:
                cdm.close(session)
        asyncio.run(probe())
        return
    if args.probe_alac:
        from gamdl.muxer import Muxer
        from apple_music import inspect_alac
        with tempfile.TemporaryDirectory(prefix="qrip-native-probe-") as temp:
            output = Path(temp) / "probe.m4a"
            Muxer().remux_file(args.probe_alac, output)
            print(json.dumps({"native_probe": True, **inspect_alac(output)}))
        return
    token = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory(prefix="qrip-apple-session-") as temp:
        connection = args.connection_file or Path(temp) / "connection.json"
        # Never print credentials or put them in process arguments/shell history.
        descriptor = os.open(connection, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(descriptor, "w") as file:
                json.dump({"api_url": f"http://127.0.0.1:{args.port}", "api_token": token,
                           "pid": os.getpid()}, file)
            app = create_app(backend=AppleMusicBackend(args.output), api_token=token, wrapper_url=args.wrapper_url)
            print(f"Connection file: {connection}", flush=True)
            print(f"API documentation: http://127.0.0.1:{args.port}/docs", flush=True)
            # Uvicorn replays termination signals after shutdown. Convert the
            # replay into an exception so the private connection file and its
            # token are removed before the development process exits (#100).
            previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
            try:
                uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
            except KeyboardInterrupt:
                pass
            finally:
                signal.signal(signal.SIGTERM, previous)
        finally:
            connection.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
