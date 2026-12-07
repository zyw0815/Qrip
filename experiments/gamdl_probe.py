"""Exercise Gamdl's packaged native code with locally generated audio.

From the repo root, run with PYTHONPATH=python and an isolated environment
containing requirements-build.txt and gamdl==4.1.3. FFmpeg and FFprobe are
used for the fixtures and playback checks only.
"""

import asyncio
import hashlib
import json
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import httpx
from gamdl.media import HttpStream, SongCodec
from gamdl.muxer import Muxer
from gamdl.stream import Streamer, StreamProgress

from server import app


class FixtureHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def generate_audio(folder: Path, codec: str, sample_rate: int) -> Path:
    source = folder / f"{codec}.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            f"sine=frequency=440:sample_rate={sample_rate}:duration=2",
            "-c:a", codec, "-movflags", "+empty_moov+default_base_moof+skip_trailer",
            "-frag_duration", "250000", str(source),
        ],
        check=True,
    )
    return source


def decoded_checksum(path: Path) -> str:
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
         "-map", "0:a:0", "-f", "s32le", "-"],
        check=True, stdout=subprocess.PIPE,
    )
    assert result.stdout, "no decoded audio"
    return hashlib.sha256(result.stdout).hexdigest()


def check_m4a(muxer: Muxer, source: Path, codec: str, sample_rate: int) -> None:
    output = source.with_suffix(".m4a")
    muxer.remux_file(source, output)
    stream = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
        "stream=codec_name,sample_rate", "-of", "json", str(output),
    ]))["streams"][0]
    assert stream == {"codec_name": codec, "sample_rate": str(sample_rate)}, stream
    assert decoded_checksum(output) == decoded_checksum(source), "decoded audio changed"

    truncated = source.with_name("truncated.mp4")
    rejected_output = source.with_name("truncated.m4a")
    truncated.write_bytes(source.read_bytes()[:-7])
    try:
        muxer.remux_file(truncated, rejected_output)
    except (ValueError, OSError, RuntimeError):
        assert not rejected_output.exists(), "a truncated source published an output file"
    else:
        raise AssertionError("Gamdl accepted the truncated fixture")
    finally:
        truncated.unlink()


async def transfer_fixtures(
    folder: Path, base_url: str, fixtures: list[tuple[Path, str, int, SongCodec]]
) -> None:
    muxer = Muxer()
    for original, codec, sample_rate, gamdl_codec in fixtures:
        source = HttpStream(f"{base_url}/{original.name}", codec=gamdl_codec)
        transferred = folder / f"{codec}-received.mp4"
        progress: list[StreamProgress] = []
        async with Streamer(source, chunk_size=1024) as streamer:
            assert streamer.decryption_method == "none"
            await streamer.save(transferred, progress_callback=progress.append)
        assert len(progress) > 1 and progress[-1].percentage == 100.0
        assert progress[-1].emitted_bytes == progress[-1].total_bytes == original.stat().st_size
        assert transferred.read_bytes() == original.read_bytes()
        check_m4a(muxer, transferred, codec, sample_rate)
        print(f"{codec.upper()} {sample_rate} Hz: {len(progress)} progress events; PCM matches; truncation rejected")

    def cancel(_progress: StreamProgress) -> None:
        raise asyncio.CancelledError

    original, _, _, gamdl_codec = fixtures[0]
    cancelled_output = folder / "cancelled.mp4"
    source = HttpStream(f"{base_url}/{original.name}", codec=gamdl_codec)
    try:
        async with Streamer(source, chunk_size=1024) as streamer:
            await streamer.save(cancelled_output, progress_callback=cancel)
    except asyncio.CancelledError:
        assert not cancelled_output.exists() and not list(folder.glob(".gamdl-*.part"))
    else:
        raise AssertionError("cancelled transfer completed")
    print("Cancellation: output and partial file cleaned up")


async def main() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://qrip") as client:
        response = await client.get("/health")
        assert response.status_code == 200 and response.json() == {"status": "ok", "service": "qrip"}
    print(f"Qrip /health OK with Gamdl {version('gamdl')}")

    with TemporaryDirectory(prefix="qrip-gamdl-fixtures-") as tmp:
        folder = Path(tmp)
        fixtures = [
            (generate_audio(folder, "aac", 44100), "aac", 44100, SongCodec.AAC_WEB),
            (generate_audio(folder, "alac", 96000), "alac", 96000, SongCodec.ALAC_HIRES),
        ]
        handler = partial(FixtureHandler, directory=str(folder))
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                await transfer_fixtures(folder, f"http://127.0.0.1:{server.server_port}", fixtures)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    asyncio.run(main())
