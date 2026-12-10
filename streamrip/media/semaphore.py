import asyncio
from contextlib import nullcontext

from ..config import DownloadsConfig

_unlimited = nullcontext()
_global_semaphore: None | tuple[int, asyncio.Semaphore] = None


def global_download_semaphore(c: DownloadsConfig) -> asyncio.Semaphore | nullcontext:
    """A global semaphore that limit the number of total tracks being downloaded
    at once.

    If concurrency is disabled in the config, the semaphore is set to 1.
    Otherwise it's set to `max_connections`.
    A negative `max_connections` value means there is no maximum and no semaphore is used.

    Qrip changes this limit only between fully drained queue items (#137).
    """
    global _unlimited, _global_semaphore

    if c.concurrency:
        max_connections = c.max_connections if c.max_connections > 0 else None
    else:
        max_connections = 1

    if max_connections is None:
        return _unlimited

    if max_connections <= 0:
        raise Exception(f"{max_connections = } too small")

    loop = asyncio.get_running_loop()
    if _global_semaphore is None or _global_semaphore[0] != max_connections or _global_semaphore[1]._loop not in (None, loop):
        # Qrip snapshots a new limit for each serial queue item. Old collection
        # workers are drained before handoff, so their semaphore is never reused
        # with a new limit or event loop (#137).
        _global_semaphore = (max_connections, asyncio.Semaphore(max_connections))

    return _global_semaphore[1]
