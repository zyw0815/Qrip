"""Bounded structural history retained after saved-session recovery (#129)."""
import json
import os
from pathlib import Path
import tempfile
import time

from apple_session_diagnostics import (CODES, NATIVE_CODES, RESTORE_CODES, STAGES, CONNECT_STEPS, CONNECT_SERVICES,
    SESSION_STATES, SESSION_BLOCKERS, REQUEST_STEPS, VALIDATION_STAGES, VALIDATION_REASONS, integer, native_diagnostic)
from apple_worker import OPERATIONS as WORKER_OPERATIONS, STATES as WORKER_STATES

EVENTS = {'backend_started', 'session_request_started', 'session_request_failed', 'session_connected',
    'session_closed', 'logout_requested', 'logout_confirmed', 'logout_unconfirmed', 'download_started', 'authentication_lost', 'service_observed',
    'backend_stopping', 'restore_state_changed', 'restore_skipped', 'restore_retry_scheduled', 'account_status', 'worker_request',
    'service_health_checked', 'queue_held', 'queue_released', 'session_rechecked'}
RESTORE_STATES = {'not_started', 'not_needed', 'restoring', 'complete', 'failed'}
LIMIT = 64
MAX_INTEGER = 2**53 - 1
_recorder = None


def sanitize_service(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, choices in [('observation', {'available', 'unavailable', 'external'}),
            ('runtime_kind', {'lima', 'wsl2', 'external'}),
            ('active_state', {'active', 'inactive', 'failed', 'activating', 'deactivating', 'reloading', 'maintenance'}),
            ('result', {'success', 'exit-code', 'signal', 'core-dump', 'watchdog', 'timeout', 'start-limit-hit', 'resources', 'protocol'})]:
        if isinstance(value.get(key), str) and value[key] in choices:
            result[key] = value[key]
    for key in ('main_pid', 'restarts', 'exit_status', 'started_monotonic_us'):
        number = integer(value.get(key), 0, MAX_INTEGER if key == 'started_monotonic_us' else 2**31 - 1)
        if number is not None:
            result[key] = number
    if isinstance(value.get('children'), list):
        result['children'] = []
        for child in value['children'][:8]:
            if not isinstance(child, dict):
                continue
            pid, started = integer(child.get('pid'), 1, 2**31 - 1), integer(child.get('started_ticks'), 0, MAX_INTEGER)
            if pid is not None and started is not None:
                row = {'pid': pid, 'started_ticks': started}
                if row not in result['children']:
                    result['children'].append(row)
    return result


def sanitize_lifecycle(value):
    if not isinstance(value, dict) or type(value.get('schema_version')) is not int or value['schema_version'] != 1 or not isinstance(value.get('events'), list):
        return None
    events = []
    for source in value['events'][-LIMIT:]:
        if not isinstance(source, dict) or not isinstance(source.get('event'), str) or source['event'] not in EVENTS:
            continue
        row = {'event': source['event']}
        for key in ('sequence', 'timestamp_ms', 'elapsed_ms'):
            number = integer(source.get(key), 1 if key == 'sequence' else 0, MAX_INTEGER)
            if number is not None:
                row[key] = number
        if not all(key in row for key in ('sequence', 'timestamp_ms', 'elapsed_ms')):
            continue
        for key, choices in [('operation', {'login', 'challenge', 'restore', 'download'}),
                ('code', CODES | RESTORE_CODES | {'session_restore_cancelled'}), ('native_code', NATIVE_CODES), ('stage', STAGES),
                ('request_step', REQUEST_STEPS), ('validation_stage', VALIDATION_STAGES), ('validation_reason', VALIDATION_REASONS),
                ('connect_step', CONNECT_STEPS), ('connect_service', CONNECT_SERVICES),
                ('session_state', SESSION_STATES), ('session_blocker', SESSION_BLOCKERS),
                ('health_result', {'session_only', 'logged_out', 'expired', 'busy', 'invalid', 'unavailable', 'timeout'}),
                ('worker_operation', WORKER_OPERATIONS), ('worker_state', WORKER_STATES),
                ('worker_blocking_operation', WORKER_OPERATIONS),
                ('restore_state', RESTORE_STATES),
                ('reason', {'api_capability_missing', 'disabled', 'already_running', 'already_attempted', 'no_saved_session'})]:
            if isinstance(source.get(key), str) and source[key] in choices:
                row[key] = source[key]
        for key, low, high in [('http_status', 100, 599), ('connect_http_status', 100, 599),
                ('operation_count', 0, 1_000_000), ('operations', 0, 1_000_000),
                ('failure_streak', 1, 100), ('held_count', 0, 1_000_000),
                ('duration_ms', 0, 86400000), ('attempt', 1, 4), ('worker_elapsed_ms', 0, 86400000), ('worker_wait_ms', 0, 86400000), ('worker_busy_retries', 0, 10000),
                ('backend_pid', 1, 2**31 - 1), ('retry_delay_s', 0, 3600)]:
            number = integer(source.get(key), low, high)
            if number is not None:
                row[key] = number
        for key in ('automatic', 'authenticated', 'saved_session', 'recovery_required'):
            if type(source.get(key)) is bool:
                row[key] = source[key]
        native = native_diagnostic(source.get('native'))
        if native and row['event'] == 'session_request_failed':
            row['native'] = native
        service = sanitize_service(source.get('service'))
        if service:
            row['service'] = service
        events.append(row)
    return {'schema_version': 1, 'events': events}


class Recorder:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else None
        self.started = time.monotonic()
        self.events = []
        self.last_account = None
        try:
            if self.path and not self.path.is_symlink() and self.path.stat().st_size <= 131072:
                self.events = (sanitize_lifecycle(json.loads(self.path.read_text())) or {}).get('events', [])
        except (OSError, ValueError):
            pass
        self.sequence = max((row['sequence'] for row in self.events), default=0)
        self.record('backend_started', backend_pid=os.getpid())

    def record(self, event, **fields):
        self.sequence = self.sequence % MAX_INTEGER + 1
        row = {'event': event, 'sequence': self.sequence, 'timestamp_ms': int(time.time() * 1000),
            'elapsed_ms': max(0, int((time.monotonic() - self.started) * 1000)), **fields}
        safe = sanitize_lifecycle({'schema_version': 1, 'events': [row]})['events']
        if not safe:
            return
        self.events = (self.events + safe)[-LIMIT:]
        temporary = None
        try:
            if self.path is not None and not self.path.is_symlink():
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                        prefix='.session-lifecycle-', delete=False) as output:
                    temporary = Path(output.name)
                    json.dump(self.snapshot(), output)
                os.replace(temporary, self.path)
        except OSError:
            pass  # A diagnostic disk failure must not interrupt sign-in/downloads.
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def snapshot(self):
        return sanitize_lifecycle({'schema_version': 1, 'events': self.events})


def get_recorder():
    global _recorder
    if _recorder is None:
        import click
        directory = Path(os.environ.get('QRIP_DATA_DIR') or click.get_app_dir('Qrip'))
        _recorder = Recorder(directory / 'apple-session-lifecycle.json')
    return _recorder


def record(event, **fields):
    get_recorder().record(event, **fields)


def account_status(provider, restore):
    # Auth polling is frequent; retain transitions, not an unbounded poll log.
    fields = {'authenticated': provider.get('authenticated') is True,
        'recovery_required': provider.get('session_recovery_required') is True,
        'saved_session': restore.get('saved_session') is True, 'restore_state': restore.get('state')}
    recorder = get_recorder()
    if recorder.last_account != fields:
        recorder.record('account_status', **fields)
        recorder.last_account = fields


# Query only systemd properties and numeric /proc identities. Never read a
# command line, environment, session file or unfiltered journal; never start a VM.
SERVICE_SCRIPT = b'''set -eu
scope=$1
service=$2
if [ "$scope" = user ]; then set -- --user; else set --; fi
details=$(systemctl "$@" show --no-pager --property=MainPID,ExecMainStartTimestampMonotonic,NRestarts,ActiveState,Result,ExecMainStatus "$service")
printf '%s\n' "$details"
main=$(printf '%s\n' "$details" | sed -n 's/^MainPID=//p')
case "$main" in ''|0|*[!0-9]*) exit 0;; esac
count=0
for task in /proc/"$main"/task/*/children; do
 [ -r "$task" ] || continue
 for child in $(cat "$task" 2>/dev/null || true); do
  case "$child" in ''|*[!0-9]*) continue;; esac
  [ -r /proc/"$child"/stat ] || continue
  line=$(cat /proc/"$child"/stat 2>/dev/null || true)
  fields=${line##*) }
  set -- $fields
  [ "$#" -ge 20 ] || continue
  shift 19
  case "$1" in ''|*[!0-9]*) continue;; esac
  printf 'Child=%s,%s\n' "$child" "$1"
  count=$((count + 1))
  [ "$count" -lt 8 ] || exit 0
 done
done
'''


def parse_service_snapshot(text):
    if not isinstance(text, str) or len(text) > 16384:
        return {'observation': 'unavailable'}
    result = {'children': []}
    properties = {'MainPID': 'main_pid', 'ExecMainStartTimestampMonotonic': 'started_monotonic_us',
        'NRestarts': 'restarts', 'ExecMainStatus': 'exit_status', 'ActiveState': 'active_state', 'Result': 'result'}
    for line in text.splitlines()[:64]:
        key, _, value = line.partition('=')
        if key in properties:
            result[properties[key]] = int(value) if value.isascii() and value.isdecimal() and len(value) < 18 else value
        elif key == 'Child':
            numbers = value.split(',')
            if len(numbers) == 2 and all(number.isascii() and number.isdecimal() and len(number) < 18 for number in numbers):
                result['children'].append(dict(zip(('pid', 'started_ticks'), map(int, numbers))))
    result = sanitize_service(result)
    return {**result, 'observation': 'available'} if 'main_pid' in result and 'active_state' in result else {'observation': 'unavailable'}


async def observe(event, **fields):
    service = {'observation': 'unavailable'}
    try:
        from apple_runtime import get_runtime
        runtime = get_runtime()
        if hasattr(runtime, 'wsl'):
            # wsl.exe --exec could boot a stopped guest just to diagnose it.
            # Keep Windows lifecycle events, but do not enter its guest here.
            service['runtime_kind'] = 'wsl2'
        elif config := runtime._lima():
            _, _, instance, unit = config
            service = {**parse_service_snapshot(await runtime._command('shell', instance, '/bin/sh', '-s', '--',
                'user', unit, input=SERVICE_SCRIPT, timeout=2)), 'runtime_kind': 'lima'}
        else:
            service = {'observation': 'external', 'runtime_kind': 'external'}
    except Exception:
        pass
    record(event, **fields, service=service)
