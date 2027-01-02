"""Only fixed slow-poll evidence belongs in the diagnostic report (#153)."""
import asyncio
from collections import deque
import unittest
from unittest.mock import patch

import httpx
import backend_timing as timing
import server


class BackendTimingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = deque(maxlen=timing.MAX_EVENTS)
        events = patch.object(timing, '_events', self.events)
        events.start()
        self.addCleanup(events.stop)

    async def test_only_known_slow_status_routes_reach_the_diagnostics_endpoint(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),
                                     base_url='http://127.0.0.1') as client:
            with patch.object(timing, 'SLOW_MS', 0):
                for path in ['/health', '/auth/status?private=hidden', '/download/status']:
                    self.assertEqual((await client.get(path)).status_code, 200)
                report = (await client.get('/apple/session-diagnostics')).json()
        events = report['backend_timing']
        self.assertEqual([e['event'] for e in events], ['auth_status', 'download_status'])
        self.assertTrue(all(e['http_status'] == 200 for e in events))
        self.assertNotIn('private', str(events))
        self.assertNotIn('hidden', str(events))

    async def test_loop_delay_is_measured_and_sampling_stops_on_cancel(self):
        with patch.object(timing, 'INTERVAL', 0.001), patch.object(timing, 'SLOW_MS', 0):
            task = asyncio.create_task(timing.watch_loop())
            try:
                # A loaded Windows runner may schedule both timers in one
                # tick. Wait for an actual sample before testing cancellation.
                async def first_sample():
                    while not self.events:
                        await asyncio.sleep(0.005)
                await asyncio.wait_for(first_sample(), timeout=2)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())
        self.assertTrue(self.events)
        self.assertTrue(all(e['event'] == 'event_loop_lag' and e['elapsed_ms'] >= 0 for e in self.events))

    async def test_fast_polls_are_ignored_and_history_is_bounded(self):
        timing.record('auth_status', 1, 200)
        self.assertFalse(self.events)
        for index in range(60):
            timing.record('event_loop_lag', 2000 + index)
        self.assertEqual(len(timing.snapshot()), 32)
        self.assertEqual(timing.snapshot()[-1]['elapsed_ms'], 2059)
