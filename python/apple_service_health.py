"""Read-only Apple service observations and per-queue failure isolation (#165)."""
import asyncio
from time import monotonic

import apple_session_lifecycle as lifecycle
from apple_session_diagnostics import SESSION_STATES, integer

_COUNTERS = ('operation_count', 'operations')
_GATEWAY_ERRORS = (502, 504)
_LOCAL_FAILURES = (None, 'worker_unavailable', 'worker_io_error', 'worker_protocol_error',
                   'worker_timeout', 'worker_recycle', 'worker_spawn_failed', 'internal_error')


def session_fields(status, session):
    state = session.get('state')
    if not isinstance(state, str) or state not in SESSION_STATES:
        state = 'unknown'
    counts = {key: integer(session[key], 0, 1_000_000) for key in _COUNTERS if key in session}
    fields = {'session_state': state, **{k: v for k, v in counts.items() if v is not None}}
    if state in ('challenge', 'challenge_required', 'requires_2fa'):
        fields['session_blocker'] = 'verification'
    elif status == 202 or state in ('authenticating', 'restoring', 'busy'):
        fields['session_blocker'] = 'service_busy'
    elif None in counts.values() or len(set(counts.values())) > 1:
        fields['session_blocker'] = 'invalid_counts'
    elif any(counts.values()):
        fields['session_blocker'] = 'operations_active'
    return fields


class ServiceGuard:
    """Count final track outcomes, never attempts or individual nested exceptions."""

    def __init__(self):
        self.operation = None
        self.streak = 0
        self.last = 0
        self.observed = 0

    @property
    def tripped(self):
        return self.streak >= 2

    def observe(self, diagnostic):
        if self.tripped:
            return
        self.observed += 1
        rows = diagnostic.get('exceptions') if isinstance(diagnostic, dict) else None
        causes = [row for row in rows if isinstance(row, dict) and 'http_status' in row] if isinstance(rows, list) else []
        cause = causes[0] if len(causes) == 1 else {}
        if (cause.get('service') != 'wrapper' or cause.get('operation') not in ('wrapper_context', 'wrapper_playback')
                or cause.get('http_status') not in _GATEWAY_ERRORS or cause.get('bridge_code') not in _LOCAL_FAILURES
                or cause.get('bridge_retryable') is False):
            self.streak = 0
            return
        now = monotonic()
        operation = cause['operation'].removeprefix('wrapper_')
        self.streak = self.streak + 1 if operation == self.operation and now - self.last <= 120 else 1
        self.operation, self.last = operation, now


async def check_health(guard, *, timeout=3):
    """A healthy session endpoint does not clear a failed operation's hold."""
    from apple_integration import _restore_step, wrapper_request
    fields = {'worker_operation': guard.operation, 'failure_streak': guard.streak}
    diagnostic = {}
    try:
        status, session = await _restore_step(wrapper_request('GET', '/session', diagnostic=diagnostic), timeout)
        fields.update(http_status=status, **session_fields(status, session))
        state = fields['session_state']
        if fields.get('session_blocker') == 'invalid_counts':
            result = 'invalid'
        elif fields.get('session_blocker'):
            result = 'busy'
        elif status == 200 and state in ('expired', 'logged_out', 'authenticated'):
            result = 'session_only' if state == 'authenticated' else state
        else:
            result = 'invalid'
    except asyncio.TimeoutError:
        result = 'timeout'
    except Exception as error:
        status, code = diagnostic.get('http_status'), diagnostic.get('native_code')
        fields.update(http_status=status, native_code=code)
        if status in (401, 403) and code in ('authentication_required', 'session_expired'):
            result = 'expired' if code == 'session_expired' else 'logged_out'
        elif code in ('worker_busy', 'session_in_use') or getattr(error, 'code', None) == 'session_busy':
            result = 'busy'
        elif getattr(error, 'code', None) == 'session_timeout':
            result = 'timeout'
        else:
            result = 'unavailable'
    lifecycle.record('service_health_checked', health_result=result, **fields)
    return result
