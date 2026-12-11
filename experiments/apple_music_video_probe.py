"""Opt-in MV experiment; no login, configuration writes, or production queue changes.

Run with PYTHONPATH=python and the project's validation environment. A local
Wrapper must already be authenticated. Never print raw API payloads or stream URLs.
"""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import traceback
from urllib.parse import urlsplit

from apple_music import AppleMusicBackend, public_error


def video_id(url):
    from gamdl.media.exceptions import UnsupportedMediaError
    from gamdl.media.url import AppleMusicUrlInfo
    try:
        parsed = AppleMusicUrlInfo.parse(url)
    except UnsupportedMediaError:
        raise ValueError('A catalog Apple Music MV URL is required') from None
    if parsed.type != 'music-video' or parsed.is_library or not parsed.id.isdecimal():
        raise ValueError('A catalog Apple Music MV URL is required')
    return parsed.id


def inspect_video(path, expected_ms=None):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
        'stream=codec_type,codec_name,width,height,duration:stream_disposition=attached_pic:format=duration',
        '-of', 'json', str(path)], capture_output=True, check=True, text=True)
    raw = json.loads(result.stdout)
    videos = [s for s in raw.get('streams', []) if s.get('codec_type') == 'video'
        and not s.get('disposition', {}).get('attached_pic')]
    audio = [s for s in raw.get('streams', []) if s.get('codec_type') == 'audio']
    if not videos or not audio or not videos[0].get('width') or not videos[0].get('height'):
        raise ValueError('Both a nonempty video and audio track are required')
    duration = float(raw['format']['duration'])
    if duration <= 0 or (expected_ms and abs(duration - expected_ms / 1000) > 2):
        raise ValueError('MV duration does not match catalog metadata')
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-err_detect',
        'explode', '-i', str(path), '-map', '0:v:0', '-map', '0:a:0',
        '-f', 'null', '-'], capture_output=True, check=True, timeout=600)
    with path.open('rb') as source:
        checksum = hashlib.file_digest(source, 'sha256').hexdigest()
    return {'streams': raw['streams'], 'duration': duration,
        'bytes': path.stat().st_size, 'sha256': checksum, 'full_decode': 'passed'}


def failure_details(error):
    # Fixed vocabulary only: native exceptions can contain signed URLs.
    message = str(error).lower()
    terms = ('encrypted', 'decrypt', 'key', 'certificate', 'tls', 'request',
        'connect', 'http', 'timed out', 'unsupported', 'fragment', 'sample',
        'content', '403', '404', '502', 'missing', 'not provided', 'not found')
    without_urls = re.sub(r'(?:https?|skd)://\S+', '<url>', message)
    categories = {
        'Streaming server returned an unexpected HTTP status': 'media_http_rejected',
        'Decryption key ID does not match the encrypted media': 'content_key_id_mismatch',
    }
    result = {'terms': [term for term in terms if term in without_urls],
        'category': categories.get(str(error), 'unclassified'),
        'http_status_candidates': sorted(set(re.findall(r'\b[45][0-9]{2}\b', without_urls))),
        'errno': getattr(error, 'errno', None),
        'frames': [{'module': Path(frame.filename).name, 'function': frame.name,
            'line': frame.lineno} for frame in traceback.extract_tb(error.__traceback__)[-6:]]}
    if str(error) in categories:
        result['native_literal'] = str(error)
    return result


async def stream_summary(source):
    info = await source.get_drm_info()
    segments = await source.get_segments()
    return {'codec': source.codec, 'origin': source.origin,
        'width': getattr(source, 'width', None), 'height': getattr(source, 'height', None),
        'bitrate': source.bitrate, 'segments': len(segments),
        'duration': sum(s.duration or 0 for s in segments),
        'encrypted': bool(info.encryption_method),
        'widevine_signaling': bool(info.widevine_pssh),
        'fairplay_signaling': bool(info.fairplay_streaming)}


async def probe(args):
    from gamdl.api import ItunesApi
    from gamdl.download import Downloader, TagResolver
    from gamdl.drm import Drm
    from gamdl.media import MusicVideo
    report = {'schema_version': 1, 'live': True, 'stage': 'connect', 'outcome': 'failed'}
    backend = AppleMusicBackend(args.output)
    itunes = None
    drm = None
    try:
        async with asyncio.timeout(args.timeout):
            status = await backend.connect_wrapper(args.wrapper_url)
            report['account'] = {'authenticated': status['authenticated'], 'storefront': status['storefront']}
            report['stage'] = 'catalog'
            if args.url:
                identifier = video_id(args.url)
            else:
                response = await backend.api.get_search_results(args.search, types='music-videos', limit=3)
                rows = response.get('results', {}).get('music-videos', {}).get('data', [])
                if not rows:
                    raise ValueError('No catalog MV found in this account storefront')
                identifier = rows[0]['id']
            media = MusicVideo.from_id(identifier, api=backend.api)
            metadata = await media.get_metadata()
            attrs = metadata['attributes']
            report['media'] = {'id': identifier, 'title': attrs.get('name'),
                'artist': attrs.get('artistName'), 'duration_ms': attrs.get('durationInMillis')}
            report['stage'] = 'itunes_connect'
            itunes = await ItunesApi.create(storefront=backend.api.storefront)
            stream_itunes = itunes if args.source == 'auto' else None
            report['source_preference'] = args.source
            report['stage'] = 'streams'
            streams = await media.get_streams(max_height=args.max_height,
                wrapper_api=backend.wrapper, itunes_api=stream_itunes)
            report['video'] = await stream_summary(streams.video)
            report['audio'] = await stream_summary(streams.audio)
            if args.inspect_only:
                report.update(stage='inspected', outcome='passed', full_download=False)
                return report
            args.output.mkdir(parents=True, exist_ok=True)
            final = args.output / f'{identifier}.mp4'
            if final.exists():
                raise FileExistsError('Probe never overwrites an existing output')
            # Keep unverified files private; only publish after full AV decoding.
            with TemporaryDirectory(prefix='.mv-probe-', dir=args.output) as temporary:
                directory = Path(temporary)
                staged = directory / 'video.mp4'
                last_stage = None

                def event(value):
                    nonlocal last_stage
                    stage = getattr(value.stage, 'value', str(value.stage))
                    state = getattr(value.state, 'value', str(value.state))
                    if state != 'progress':
                        report.setdefault('events', []).append({'stage': stage,
                            'state': state, 'track': value.track})
                    if stage != last_stage:
                        report['stage'] = stage
                        print(json.dumps({'stage': stage}), flush=True)
                        last_stage = stage

                if args.drm == 'widevine':
                    drm = Drm.from_widevine(backend.api)
                report['drm_backend'] = args.drm
                downloader = Downloader(drm=drm, wrapper_api=backend.wrapper, itunes_api=stream_itunes,
                    tag_resolver=TagResolver(wrapper_api=backend.wrapper, itunes_api=itunes),
                    concurrency=2, temp_path=directory)
                report['stage'] = 'download'
                await downloader.download(media, staged, max_height=args.max_height,
                    video_extension='.mp4', include_cover=False, event_callback=event)
                report['stage'] = 'verification'
                report['verification'] = await asyncio.to_thread(inspect_video, staged, attrs.get('durationInMillis'))
                staged.rename(final)
            report.update(stage='completed', outcome='passed', full_download=True, output=str(final))
    except Exception as error:
        report['error'] = public_error(error)
        report['failure_details'] = failure_details(error)
        failed = next((event for event in report.get('events', []) if event['state'] == 'failed'), None)
        if failed:
            report.update(stage=failed['stage'], failed_track=failed['track'])
    finally:
        if itunes is not None:
            await itunes.aclose()
        await backend.close()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--url')
    selection.add_argument('--search')
    parser.add_argument('--wrapper-url', default='http://127.0.0.1:18080')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--max-height', type=int, default=1080)
    parser.add_argument('--timeout', type=float, default=900)
    parser.add_argument('--inspect-only', action='store_true')
    parser.add_argument('--source', choices=('auto', 'web'), default='auto')
    parser.add_argument('--drm', choices=('none', 'widevine'), default='none')
    args = parser.parse_args()
    endpoint = urlsplit(args.wrapper_url)
    if endpoint.scheme != 'http' or endpoint.hostname != '127.0.0.1' or endpoint.username or endpoint.password or endpoint.path not in ('', '/') or endpoint.query or endpoint.fragment:
        parser.error('Wrapper must use IPv4 loopback HTTP')
    if args.max_height <= 0 or args.timeout <= 0:
        parser.error('Height and timeout must be positive')
    if args.url:
        try:
            video_id(args.url)
        except Exception:
            parser.error('A catalog Apple Music MV URL is required')
    report = asyncio.run(probe(args))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['outcome'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
