"""Bounded collection workers; a cancelled batch owns children until drained (#137)."""
import asyncio


def track_limit(value):
    return value if type(value) is int and 1 <= value <= 5 else 1


class LiveLimit:
    """Queue-owned, event-loop-only admission gate; never cancel in-flight work."""

    def __init__(self, item, value):
        self.item = item
        self.active = 0
        self.changed = asyncio.Event()
        self.resize(value)
        item["initial_parallel_tracks"] = self.value
        item["peak_parallel_tracks"] = 0

    def resize(self, value):
        self.item["max_parallel_tracks"] = self.value = track_limit(value)
        self.changed.set()


async def bounded_map(rows, function, limit):
    rows = list(rows)
    results = [None] * len(rows)
    live = isinstance(limit, LiveLimit)
    gate = limit if live else LiveLimit({}, limit)
    cursor = 0
    stopped = False

    async def worker():
        nonlocal cursor, stopped
        while not stopped and cursor < len(rows):
            if gate.item.get("paused") or gate.active >= gate.value:
                gate.changed.clear()
                await gate.changed.wait()
                continue
            # Reserve a slot and a row together, with no await in between.
            index = cursor
            cursor += 1
            gate.active += 1
            gate.item["peak_parallel_tracks"] = max(gate.item["peak_parallel_tracks"], gate.active)
            try:
                results[index] = await function(rows[index])
            except BaseException:
                # The gather callback runs later. Close admissions now, before
                # releasing this slot and waking any waiting sibling.
                stopped = True
                raise
            finally:
                gate.active -= 1
                gate.changed.set()

    tasks = [asyncio.create_task(worker()) for _ in range(min(5 if live else gate.value, len(rows)))]
    batch = asyncio.gather(*tasks)
    try:
        await asyncio.shield(batch)
    except BaseException:
        # Do not let a sibling keep writing after cleanup or queue handoff.
        for task in tasks:
            # Shield the initial gather too: repeated parent cancellation must
            # never interrupt a child's async finally while it closes files.
            if not task.done() and not task.cancelling():
                task.cancel()
        drained = asyncio.gather(*tasks, batch, return_exceptions=True)
        while not drained.done():
            try:
                await asyncio.shield(drained)
            except asyncio.CancelledError:
                continue
        raise
    return results
