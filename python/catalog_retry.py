"""Bounded reconnects for read-only download preparation (#166)."""
import asyncio

DELAYS = (1, 2, 4)


async def read_catalog(item, read, gate, retryable):
    """Keep the queue slot and original quality. The owning task handles cancel."""
    phase = item.get('phase')
    try:
        for attempt in range(len(DELAYS) + 1):
            await gate()
            try:
                return await read()
            except Exception as error:
                if attempt == len(DELAYS) or not retryable(error):
                    raise
            item.update(phase='reconnecting', reconnect_attempt=attempt + 1,
                        reconnect_limit=len(DELAYS), speed='0')
            await asyncio.sleep(DELAYS[attempt])
    finally:
        item.pop('reconnect_attempt', None)
        item.pop('reconnect_limit', None)
        if item.get('phase') == 'reconnecting':
            item['phase'] = phase
