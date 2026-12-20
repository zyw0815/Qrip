"""Short, process-local timeline of delayed status responses (#153)."""
import asyncio
from collections import deque
import time

MAX_EVENTS = 32
INTERVAL = 1.0
SLOW_MS = 1000
STATUS_ROUTES = {'/auth/status': 'auth_status', '/download/status': 'download_status'}
_events = deque(maxlen=MAX_EVENTS)


def record(event: str, elapsed_ms: int, http_status: int | None = None):
    if elapsed_ms < SLOW_MS or event not in ('event_loop_lag', 'auth_status', 'download_status'):
        return
    row = {'event': event, 'timestamp_ms': int(time.time() * 1000), 'elapsed_ms': elapsed_ms}
    if http_status is not None:
        row['http_status'] = http_status
    _events.append(row)


async def watch_loop():
    # A delayed timer can also mean system sleep. Record the gap, not an
    # inferred cause such as CPU load, and never inspect user tasks.
    while True:
        due = time.monotonic() + INTERVAL
        await asyncio.sleep(INTERVAL)
        record('event_loop_lag', round((time.monotonic() - due) * 1000))


def snapshot():
    return list(_events)
