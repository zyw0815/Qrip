"""Conservative shared original-lossless recovery policy (#102).

Unknown evidence is never affirmative. Provider adapters retain private source
selection data separately; this module never needs URLs, headers or credentials.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import os
from pathlib import Path
import shutil
import sys
import tempfile

MIN_ATTEMPTS = 3
_FORBIDDEN = {"network", "http", "auth", "license", "decryption", "runtime", "tool", "io", "permission", "unsupported", "metadata", "postprocess", "conversion", "validator_disagreement", "cancelled"}
_CORRUPTION = {"frame_crc8", "frame_crc16", "frame_invalid", "sample_corruption"}
_AMBIGUITY = {"truncation_unknown", "original_ambiguity"}


def normalize_variant(value):
    if not isinstance(value, dict) or value.get("codec") not in ("alac", "flac"):
        return None
    bits, rate = value.get("bit_depth"), value.get("sample_rate")
    if type(bits) is not int or type(rate) is not int or not 0 < bits <= 64 or not 0 < rate <= 1536000:
        return None
    return {"codec": value["codec"], "bit_depth": bits, "sample_rate": rate}


def variant_key(value):
    normalized = normalize_variant(value)
    return tuple(normalized[key] for key in ("codec", "bit_depth", "sample_rate")) if normalized else None


def same_variant(left, right):
    return variant_key(left) is not None and variant_key(left) == variant_key(right)


def strictly_lower(candidate, original):
    candidate, original = normalize_variant(candidate), normalize_variant(original)
    return bool(candidate and original and candidate["codec"] == original["codec"]
        and candidate["bit_depth"] <= original["bit_depth"] and candidate["sample_rate"] <= original["sample_rate"]
        and (candidate["bit_depth"] < original["bit_depth"] or candidate["sample_rate"] < original["sample_rate"]))


def assess_recovery(attempts, *, automatic_used=False):
    """Return {eligible, reason_code, mode}; requires three independent attempts.

    Evidence keys: attempt_id, variant, fault_class, failure_signature,
    raw_sha256/audio_sha256, stage='original', postprocess_untouched=True,
    tools_healthy=True, strict_decode='media_invalid'; automatic additionally
    needs transfer_complete/source_certain/plaintext_certain all explicitly True.
    """
    denied = {"eligible": False, "reason_code": "recovery_unavailable", "mode": None}
    if automatic_used or len(attempts) < MIN_ATTEMPTS:
        return denied
    recent = list(attempts[-MIN_ATTEMPTS:])
    if len({entry.get("attempt_id") for entry in recent}) != MIN_ATTEMPTS or any(not entry.get("attempt_id") for entry in recent):
        return denied
    first = recent[0]
    if normalize_variant(first.get("variant")) is None or any(not same_variant(entry.get("variant"), first["variant"]) for entry in recent):
        return denied
    if any(entry.get("fault_class") in _FORBIDDEN or entry.get("stage") != "original"
           or entry.get("postprocess_untouched") is not True or entry.get("tools_healthy") is not True for entry in recent):
        return denied
    if any(entry.get("actual_variant") is not None and not same_variant(entry["actual_variant"], entry["variant"]) for entry in recent):
        return denied
    # A partially demuxed packet list is not a complete original fingerprint.
    fingerprints = [("audio", entry.get("audio_sha256")) if entry.get("fingerprint_complete") is True
                    else ("raw", entry.get("raw_sha256") if entry.get("raw_fingerprint_complete") is True else None) for entry in recent]
    if any(not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value) for _, value in fingerprints) or len(set(fingerprints)) != 1:
        return denied
    signature = first.get("failure_signature")
    if not signature or any(entry.get("failure_signature") != signature for entry in recent):
        return denied
    if all(entry.get("fault_class") == "media_corruption" and entry.get("transfer_complete") is True
           and entry.get("http_status") == 200 and entry.get("content_encoding") == "identity"
           and type(entry.get("declared_bytes")) is int and entry["declared_bytes"] > 0
           and entry.get("received_bytes") == entry["declared_bytes"]
           and entry.get("source_certain") is True and entry.get("plaintext_certain") is True
           and entry.get("non_truncation_proven") is True and entry.get("integrity") == "corrupt" and entry.get("strict_decode") == "media_invalid" for entry in recent) and signature in _CORRUPTION:
        return {"eligible": True, "reason_code": "stable_source_corruption", "mode": "automatic"}
    if all(entry.get("fault_class") in _AMBIGUITY and entry.get("strict_decode") == "media_invalid" for entry in recent):
        reason = "repeated_truncation" if all(entry.get("fault_class") == "truncation_unknown" for entry in recent) else "original_audio_ambiguous"
        return {"eligible": True, "reason_code": reason, "mode": "confirmation"}
    return denied


def assess_short_response(attempts, *, automatic_used=False):
    """Qobuz early EOF before a usable FLAC header: offer, never auto-lower (#147).

    Three independent successful HTTP audio responses with the same source
    specs/declared size must end prematurely. Network resets/timeouts, unknown
    framing and non-audio replies cannot produce this confirmation offer.
    """
    denied = {"eligible": False, "reason_code": "recovery_unavailable", "mode": None}
    if automatic_used or len(attempts) < MIN_ATTEMPTS:
        return denied
    recent = attempts[-MIN_ATTEMPTS:]
    if len({entry.get('attempt_id') for entry in recent}) != MIN_ATTEMPTS or any(not entry.get('attempt_id') for entry in recent):
        return denied
    first = recent[0]
    if normalize_variant(first.get('variant')) is None or first['variant']['codec'] != 'flac':
        return denied
    for entry in recent:
        if (not same_variant(entry.get('variant'), first['variant'])
                or entry.get('fault_class') != 'truncation_unknown' or entry.get('early_eof') is not True
                or entry.get('stage') != 'original' or entry.get('postprocess_untouched') is not True
                or entry.get('http_status') != 200 or entry.get('content_encoding') != 'identity'
                or entry.get('mime') not in ('audio/flac', 'audio/x-flac', 'application/octet-stream')
                or type(entry.get('declared_bytes')) is not int or entry['declared_bytes'] <= 0
                or entry['declared_bytes'] != first.get('declared_bytes')
                or type(entry.get('received_bytes')) is not int or not 0 <= entry['received_bytes'] < 2**17
                or type(entry.get('partial_bytes')) is not int or not 0 <= entry['partial_bytes'] < 2**17
                or entry['received_bytes'] + entry['partial_bytes'] >= entry['declared_bytes']
                or entry.get('transfer_complete') is not False):
            return denied
    return {"eligible": True, "reason_code": "repeated_short_response", "mode": "confirmation"}


def tool_path(name):
    override = os.environ.get("QRIP_" + name.upper())
    if override:
        return override if Path(override).is_file() else None
    if getattr(sys, "frozen", False):
        root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        candidate = root / "audio-tools" / (name + (".exe" if sys.platform == "win32" else ""))
        return str(candidate) if candidate.is_file() else None
    return shutil.which(name)


async def run_tool(name, *args, timeout=300):
    """Private output only; callers classify fixed codes, never expose stderr."""
    binary = tool_path(name)
    if not binary:
        return {"status": "tool_error", "exit_code": None, "stdout": b"", "stderr": b""}
    try:
        process = await asyncio.create_subprocess_exec(binary, "-v", "error", *map(str, args),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError:
        return {"status": "tool_error", "exit_code": None, "stdout": b"", "stderr": b""}
    try:
        output, error = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        if process.returncode is None:
            process.kill()
        await process.communicate()
        return {"status": "tool_error", "exit_code": None, "stdout": b"", "stderr": b""}
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    return {"status": "passed" if process.returncode == 0 else "failed", "exit_code": process.returncode, "stdout": output, "stderr": error}


def _file_hash(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(1024 * 1024):
            checksum.update(chunk)
    return checksum.hexdigest()


_HEALTH = {}


async def tools_healthy(codec):
    """Known-good local encode/probe/strict-decode self-test, cached by binaries."""
    paths = (tool_path("ffmpeg"), tool_path("ffprobe"))
    if any(path is None for path in paths) or codec not in ("flac", "alac"):
        return False
    try:
        key = (codec, *[(path, Path(path).stat().st_size, Path(path).stat().st_mtime_ns) for path in paths])
    except OSError:
        return False
    if key not in _HEALTH:
        with tempfile.TemporaryDirectory(prefix="qrip-tool-check-") as temporary:
            fixture = Path(temporary) / ("known.flac" if codec == "flac" else "known.m4a")
            encoded = await run_tool("ffmpeg", "-nostdin", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.02", "-c:a", codec, fixture)
            probe = await run_tool("ffprobe", "-select_streams", "a:0", "-show_entries", "stream=codec_name", "-of", "json", fixture) if encoded["status"] == "passed" else encoded
            decoded = await run_tool("ffmpeg", "-nostdin", "-xerror", "-err_detect", "explode+crccheck", "-i", fixture, "-map", "0:a:0", "-f", "null", "-") if probe["status"] == "passed" else probe
            _HEALTH[key] = encoded["status"] == probe["status"] == decoded["status"] == "passed"
    return _HEALTH[key]


def _flac_tail_proof(path, packet, integrity_result):
    """Positive final-frame/sample evidence, not a CRC-error-string heuristic."""
    import mmap
    from verify import _parse_frame_header, _crc8, _crc16
    try:
        position, size = int(packet["pos"]), int(packet["size"])
        if position < 0 or not 4 < size <= 16 * 1024 * 1024:
            return False
        with Path(path).open("rb") as source:
            mapped = mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                if mapped[:4] != b"fLaC" or position + size != len(mapped):
                    return False
                cursor, total, fixed_block = 4, None, None
                while cursor + 4 <= position:
                    kind, length = mapped[cursor] & 127, int.from_bytes(mapped[cursor + 1:cursor + 4], "big")
                    last = bool(mapped[cursor] & 128); cursor += 4
                    if kind == 0 and length >= 34:
                        info = mapped[cursor:cursor + 34]
                        total = ((info[13] & 15) << 32) | int.from_bytes(info[14:18], "big")
                        fixed_block = int.from_bytes(info[2:4], "big")
                    cursor += length
                    if last:
                        break
                header = _parse_frame_header(mapped, position, len(mapped))
                if not header or not total:
                    return False
                hlen, blocking, block_size, number = header
                payload = mapped[position:position + size]
                end_sample = (number if blocking else number * fixed_block) + block_size
                valid = (end_sample == total and _crc8(payload[:hlen]) == payload[hlen]
                    and _crc16(payload[:-2]) == int.from_bytes(payload[-2:], "big")
                    and int(packet["pts"]) + int(packet["duration"]) == total)
                if integrity_result is None:
                    return valid
                offset = re.search(r"offset (\d+)", str(integrity_result))
                return bool(valid and offset and int(offset.group(1)) < position)
            finally:
                mapped.close()
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return False


async def _read_task(function, *args):
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


async def probe_media(path, *, variant=None, integrity_result=None):
    """Safe original-file probe; does NOT establish transport/plaintext certainty.

    Returns raw_sha256/audio_sha256, strict_decode, tools_healthy and optional
    actual_variant. `integrity_result` is a caller-owned fixed code, not stderr.
    """
    result = {"raw_sha256": None, "audio_sha256": None, "fingerprint_complete": False,
              "raw_fingerprint_complete": False, "non_truncation_proven": False, "strict_decode": "unknown", "tools_healthy": False}
    try:
        result["raw_sha256"] = await _read_task(_file_hash, path)
        result["raw_fingerprint_complete"] = True
    except OSError:
        result["strict_decode"] = "io_error"
        return result
    codec = (normalize_variant(variant) or {}).get("codec")
    if codec is None:
        codec = "flac" if str(path).lower().endswith(".flac") else "alac"
    result["tools_healthy"] = await tools_healthy(codec)
    if not result["tools_healthy"]:
        result["strict_decode"] = "tool_error"
        return result
    probe = await run_tool("ffprobe", "-select_streams", "a:0", "-show_entries", "stream=codec_name,bits_per_raw_sample,sample_rate,channels,extradata_hash,duration_ts,start_pts,time_base:packet=size,data_hash,pts,duration,pos", "-show_packets", "-show_data_hash", "sha256", "-of", "json", path)
    if probe["status"] == "passed":
        try:
            data = json.loads(probe["stdout"])
            stream = data["streams"][0]
            result["actual_variant"] = normalize_variant({"codec": stream.get("codec_name"),
                "bit_depth": int(stream.get("bits_per_raw_sample", 0)), "sample_rate": int(stream.get("sample_rate", 0))})
            packets = data.get("packets", ())
            packet_complete = bool(packets) and all(type(packet.get("size")) in (str, int)
                and str(packet["size"]).isdecimal() and int(packet["size"]) > 0
                and re.fullmatch(r"SHA256:[a-fA-F0-9]{64}", packet.get("data_hash", "")) for packet in packets)
            extra = stream.get("extradata_hash", "")
            coverage = bool(packets) and all(str(packet.get("pts", "")).lstrip("-").isdecimal()
                and str(packet.get("duration", "")).isdecimal() and int(packet["duration"]) > 0 for packet in packets)
            if coverage:
                coverage = int(packets[0]["pts"]) == int(stream.get("start_pts", 0))
                coverage = coverage and all(int(left["pts"]) + int(left["duration"]) == int(right["pts"]) for left, right in zip(packets, packets[1:]))
                coverage = coverage and int(packets[-1]["pts"]) + int(packets[-1]["duration"]) == int(stream.get("start_pts", 0)) + int(stream.get("duration_ts", -1))
            if codec == "flac" and packets:
                result["non_truncation_proven"] = await _read_task(_flac_tail_proof, path, packets[-1], integrity_result)
                coverage = coverage and await _read_task(_flac_tail_proof, path, packets[-1], None)
            if (coverage and not probe["stderr"].strip() and packet_complete and result["actual_variant"]
                    and re.fullmatch(r"SHA256:[a-fA-F0-9]{64}", extra)
                    and type(stream.get("channels")) is int and stream["channels"] > 0):
                identity = {"variant": result["actual_variant"], "channels": stream["channels"], "extradata_hash": extra,
                    "packets": [[int(packet["size"]), packet["data_hash"]] for packet in packets]}
                result["audio_sha256"] = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                result["fingerprint_complete"] = True
        except (KeyError, ValueError, TypeError, IndexError):
            pass
    decoded = await run_tool("ffmpeg", "-nostdin", "-xerror", "-err_detect", "explode+crccheck", "-i", path, "-map", "0:a:0", "-f", "null", "-")
    if decoded["status"] == "passed":
        result["strict_decode"] = "passed"
    elif decoded["status"] == "tool_error":
        result["strict_decode"] = "tool_error"
    else:
        text = decoded["stderr"].decode("utf-8", "replace").lower()
        if any(token in text for token in ("permission denied", "no such file", "no space left", "input/output error")):
            result["strict_decode"] = "io_error"
        elif any(token in text for token in ("unknown decoder", "decoder not found", "unsupported codec")):
            result["strict_decode"] = "unsupported"
        elif any(token in text for token in ("invalid data", "error decoding", "corrupt", "crc", "invalid frame", "end of file", "truncat", "decode_frame")):
            result["strict_decode"] = "media_invalid"
    return result
