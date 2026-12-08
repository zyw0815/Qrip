"""Bounded HLS initialization reads; group names are only selection hints (#120)."""
import asyncio
import copy
import struct

import httpx

MAX_INIT_BYTES = 1024 * 1024


def alac_init_specs(data):
    """Read the decoder cookie in an ALAC audio sample entry, never byte-search."""
    if not isinstance(data, bytes) or not 8 <= len(data) <= MAX_INIT_BYTES:
        return None
    budget = 512

    def boxes(start, end):
        nonlocal budget
        while start < end:
            budget -= 1
            if budget < 0 or end - start < 8:
                raise ValueError('invalid initialization')
            size, kind = struct.unpack_from('>I4s', data, start)
            header = 8
            if size == 1:
                if end - start < 16:
                    raise ValueError('invalid initialization')
                size, header = struct.unpack_from('>Q', data, start + 8)[0], 16
            if size == 0:
                size = end - start
            if size < header or start + size > end:
                raise ValueError('invalid initialization')
            yield kind, start + header, start + size
            start += size

    found = set()

    def visit(start, end, depth=0):
        if depth > 6:
            raise ValueError('invalid initialization')
        for kind, begin, finish in boxes(start, end):
            if kind in (b'moov', b'trak', b'mdia', b'minf', b'stbl'):
                visit(begin, finish, depth + 1)
            elif kind == b'stsd':
                if finish - begin < 8 or data[begin:begin + 4] != b'\0' * 4:
                    raise ValueError('invalid sample descriptions')
                count = struct.unpack_from('>I', data, begin + 4)[0]
                entries = list(boxes(begin + 8, finish))
                if not 1 <= count <= 16 or len(entries) != count:
                    raise ValueError('invalid sample descriptions')
                for codec, entry, limit in entries:
                    if codec not in (b'alac', b'enca'):
                        continue
                    if limit - entry < 28 or data[entry + 8:entry + 10] != b'\0\0':
                        raise ValueError('unsupported audio entry')
                    children = list(boxes(entry + 28, limit))
                    if codec == b'enca':
                        original = [data[x:y] for tag, a, b in children if tag == b'sinf'
                            for field, x, y in boxes(a, b) if field == b'frma']
                        if original != [b'alac']:
                            continue
                    cookies = [(a, b) for tag, a, b in children if tag == b'alac']
                    if len(cookies) != 1:
                        raise ValueError('ambiguous ALAC configuration')
                    a, b = cookies[0]
                    if b - a != 28 or data[a:a + 4] != b'\0' * 4:
                        raise ValueError('invalid ALAC configuration')
                    fields = struct.unpack_from('>IBBBBBBHIII', data, a + 4)
                    frame, version, bits, channels, rate = fields[0], fields[1], fields[2], fields[6], fields[-1]
                    if not 0 < frame <= 65536 or version != 0 or bits not in (16, 20, 24, 32) or not 1 <= channels <= 8 or not 8000 <= rate <= 384000:
                        raise ValueError('unsupported ALAC configuration')
                    found.add((rate, bits))
    try:
        visit(0, len(data))
    except (ValueError, struct.error):
        return None
    return next(iter(found)) if len(found) == 1 else None


async def bounded_get(client, url, *, byte_range=None):
    """Public CDN GET only: no ambient auth/cookies; never fetch a whole song."""
    from gamdl.transport.public import PublicTransport
    start, end = 0, MAX_INIT_BYTES - 1
    if byte_range is not None:
        parts = byte_range.split('-')
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            raise ValueError('invalid initialization range')
        start, end = map(int, parts)
        if start < 0 or not start <= end < 2**63 or end - start + 1 > MAX_INIT_BYTES:
            raise ValueError('initialization range too large')
    maximum = end - start + 1
    for _ in range(5):
        PublicTransport._validate_url(url)
        request = httpx.Request('GET', url, headers={'Range': f'bytes={start}-{end}', 'Accept-Encoding': 'identity'})
        response = await client.send(request, stream=True, auth=None, follow_redirects=False)
        try:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get('location')
                if not location:
                    raise ValueError('missing initialization redirect')
                url = str(response.url.join(location))
                continue
            response.raise_for_status()
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                raise ValueError('encoded initialization response')
            expected_length = None
            if response.status_code == 206:
                import re
                match = re.fullmatch(r'bytes (\d+)-(\d+)/(?:\d+|\*)', response.headers.get('content-range', ''))
                if not match or int(match[1]) != start or not start <= int(match[2]) <= end:
                    raise ValueError('invalid initialization response range')
                expected_length = int(match[2]) - start + 1
            elif response.status_code != 200 or start != 0:
                raise ValueError('initialization range ignored')
            length = response.headers.get('content-length')
            if length and (not length.isdigit() or int(length) > maximum):
                raise ValueError('initialization response too large')
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=16384):
                if len(data) + len(chunk) > maximum:
                    raise ValueError('initialization response too large')
                data.extend(chunk)
            if length and len(data) != int(length):
                raise ValueError('truncated initialization response')
            if expected_length is not None and len(data) != expected_length:
                raise ValueError('truncated initialization range')
            return bytes(data)
        finally:
            await response.aclose()
    raise ValueError('too many initialization redirects')


async def probe_stream_specs(stream):
    cached = getattr(stream, '_qrip_native_specs', None)
    if cached is not None:
        return cached
    getter = getattr(stream, 'get_init_segment', None)
    if not callable(getter):
        return None

    async def read():
        # Gamdl 4.1.3 owns EXT-X-MAP/byterange parsing. A private shallow copy
        # replaces only its public transport so query reads are size-bounded.
        target = copy.copy(stream)
        transport = getattr(stream, '_transport', None)
        if transport is None:
            return await target.get_init_segment()
        target._transport = copy.copy(transport)
        target._load = lambda _name, factory: factory()
        async with httpx.AsyncClient(timeout=10) as owned:
            client = transport.client if transport.client is not None else owned
            target._transport.get = lambda url, **kwargs: bounded_get(client, url, **kwargs)
            return await target.get_init_segment()
    try:
        data = await asyncio.wait_for(read(), 12)
        spec = alac_init_specs(data)
    except asyncio.CancelledError:
        raise
    except Exception:
        return None
    if spec:
        stream._qrip_native_specs = spec
    return spec
