"""Coordinate the single native worker across Qrip's HTTP clients (#134)."""
import asyncio
import httpx
from collections import deque
from functools import wraps
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

WAIT_SECONDS = 135.0  # Wrapper bounds ordinary native commands to 125 seconds.
RETRY_DELAY = .25
MAX_RETRY_DELAY = 2.0
LIMIT = 32
OPERATIONS = {'session', 'credentials', 'playback', 'context', 'login', 'challenge', 'restore', 'close'}
STATES = {'queued', 'running', 'busy', 'completed', 'failed', 'cancelled', 'wait_timeout'}
ROUTES = {
    ('GET', '/session'): ('session', 'wrapper_session'),
    ('GET', '/session/credentials'): ('credentials', 'wrapper_credentials'),
    ('GET', '/playback'): ('playback', 'wrapper_playback'),
    ('GET', '/key'): ('context', 'wrapper_context'),
    ('GET', '/context'): ('context', 'wrapper_context'),
    ('POST', '/session/login'): ('login', 'wrapper_login'),
    ('POST', '/session/challenge'): ('challenge', 'wrapper_2fa'),
    ('POST', '/session/restore'): ('restore', 'wrapper_restore'),
    ('POST', '/session/close'): ('close', 'wrapper_close'),
}
_loops = WeakKeyDictionary()


class WorkerBusyTimeout(TimeoutError):
    def __init__(self, operation, *, received_busy=False):
        super().__init__('The local audio service remained busy. Wait, then retry the task.')
        self.status_code = 503 if received_busy else None
        self._qrip_request_diagnostic = {'service': 'wrapper', 'operation': operation}
        if received_busy:
            self._qrip_request_diagnostic.update(bridge_code='worker_busy',
                bridge_retryable=True, bridge_restart_required=False)


def busy_timeout(error):
    for _ in range(4):
        if isinstance(error, WorkerBusyTimeout):
            return True
        if error is None:
            break
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return False


def _key(url):
    parsed = urlsplit(str(url))
    return parsed.scheme, parsed.hostname, parsed.port


def _gate(url):
    states = _loops.setdefault(asyncio.get_running_loop(), {})
    return states.setdefault(_key(url), Gate())


def _busy(response):
    if response.status_code != 503:
        return False
    try:
        if len(response.content) > 16384:
            return False
        body = response.json()
        error = body.get('error') if isinstance(body, dict) else None
        return (isinstance(error, dict) and error.get('code') == 'worker_busy'
            and error.get('retryable') is True and error.get('restart_required') is False)
    except (ValueError, RecursionError, httpx.StreamError):
        return False


def _row(value):
    if not isinstance(value, dict) or not isinstance(value.get('operation'), str) or value['operation'] not in OPERATIONS:
        return None
    result = {'operation': value['operation']}
    for key, choices in [('state', STATES), ('blocking_operation', OPERATIONS)]:
        if isinstance(value.get(key), str) and value[key] in choices:
            result[key] = value[key]
    for key, high in [('elapsed_ms', 86400000), ('wait_ms', 86400000),
            ('busy_retries', 10000), ('http_status', 599)]:
        number = value.get(key)
        if type(number) is int and (100 if key == 'http_status' else 0) <= number <= high:
            result[key] = number
    return result


def sanitize(value):
    if not isinstance(value, dict) or type(value.get('schema_version')) is not int or value['schema_version'] != 1:
        return None
    result = {'schema_version': 1, 'active': _row(value.get('active'))}
    for key in ('pending', 'recent'):
        rows = value.get(key)
        result[key] = [row for source in rows[-LIMIT:] if (row := _row(source))] if isinstance(rows, list) else []
    return result


async def _acquire(lock, timeout):
    acquisition = asyncio.create_task(lock.acquire())
    try:
        done, _ = await asyncio.wait({acquisition}, timeout=timeout)
        if not done:
            raise asyncio.TimeoutError
        acquisition.result()
    except BaseException:
        # Python 3.11 wait_for() can swallow cancellation if acquisition
        # completes at the same instant. Always return that lock on cancellation.
        def release_if_acquired(task):
            if not task.cancelled() and task.exception() is None and task.result():
                lock.release()
        acquisition.cancel()
        try:
            await asyncio.gather(acquisition, return_exceptions=True)
        finally:
            if acquisition.done():
                release_if_acquired(acquisition)
            else:
                acquisition.add_done_callback(release_if_acquired)
        raise


class Gate:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.active = None
        self.pending = []
        self.recent = deque(maxlen=LIMIT)

    async def request(self, send, operation, diagnostic_operation, *, retry_busy):
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + WAIT_SECONDS
        row = {'operation': operation, 'state': 'queued', 'busy_retries': 0, 'wait_ms': 0, '_started': started}
        ahead = self.active or (self.pending[0] if self.pending and self.pending[0]['state'] == 'queued' else None)
        if ahead:
            row['blocking_operation'] = ahead['operation']
        self.pending.append(row)
        received_busy = False
        delay = RETRY_DELAY
        try:
            while True:
                waiting = loop.time()
                remaining = deadline - waiting
                if remaining <= 0:
                    raise WorkerBusyTimeout(diagnostic_operation, received_busy=received_busy)
                try:
                    await _acquire(self.lock, remaining)
                except asyncio.TimeoutError:
                    raise WorkerBusyTimeout(diagnostic_operation, received_busy=received_busy) from None
                finally:
                    row['wait_ms'] += round((loop.time() - waiting) * 1000)
                self.active = row
                row['state'] = 'running'
                try:
                    response = await send()
                finally:
                    self.active = None
                    self.lock.release()
                row['http_status'] = response.status_code
                if not retry_busy or not _busy(response):
                    row['state'] = 'completed' if response.status_code < 400 else 'failed'
                    return response
                # This exact reply guarantees rejection before native execution.
                # Release the gate during backoff so a 2FA POST can make progress.
                received_busy = True
                row['state'] = 'busy'
                await response.aclose()
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise WorkerBusyTimeout(diagnostic_operation, received_busy=True)
                waiting = loop.time()
                try:
                    await asyncio.sleep(min(delay, remaining))
                finally:
                    row['wait_ms'] += round((loop.time() - waiting) * 1000)
                row['busy_retries'] += 1
                delay = min(delay * 2, MAX_RETRY_DELAY)
        except WorkerBusyTimeout:
            row['state'] = 'wait_timeout'
            raise
        except asyncio.CancelledError:
            row['state'] = 'cancelled'
            raise
        except Exception:
            row['state'] = 'failed'
            raise
        finally:
            row['elapsed_ms'] = round((loop.time() - started) * 1000)
            self.pending.remove(row)
            self.recent.append(_row(row))
            if received_busy or row['state'] in ('wait_timeout', 'cancelled'):
                # Keep contention evidence after the user reopens Qrip, while
                # leaving ordinary health polls out of the durable history.
                try:
                    from apple_session_lifecycle import record
                    record('worker_request', **{'worker_'+key: value for key, value in _row(row).items()
                        if key != 'http_status'}, http_status=row.get('http_status'))
                except Exception:
                    pass  # Diagnostics must not change download/cancel behavior.


def install_client(client, base_url, *, retry_busy=True):
    """Wrap only fixed native routes at this service; never replay a POST."""
    if getattr(client, '_qrip_worker_managed', False):
        return
    original = client.request
    base = _key(base_url)

    @wraps(original)
    async def request(method, url, **kwargs):
        parsed = urlsplit(str(url))
        route = ROUTES.get((method.upper(), parsed.path)) if _key(url) == base else None
        if route is None:
            return await original(method, url, **kwargs)
        operation, diagnostic_operation = route
        return await _gate(base_url).request(lambda: original(method, url, **kwargs),
            operation, diagnostic_operation, retry_busy=retry_busy and method.upper() == 'GET')

    client.request = request
    client._qrip_worker_managed = True


def has_work(url):
    return bool(_gate(url).pending)


def snapshot(url):
    gate = _gate(url)
    now = asyncio.get_running_loop().time()
    live = lambda row: {**row, 'elapsed_ms': round((now-row['_started'])*1000)} if row else None
    return sanitize({'schema_version': 1, 'active': live(gate.active),
        'pending': [live(row) for row in gate.pending], 'recent': list(gate.recent)})
