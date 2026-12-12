"""Bounded collection workers; a cancelled batch owns children until drained (#137)."""
import asyncio


def track_limit(value):
    return value if type(value) is int and 1 <= value <= 5 else 1


async def bounded_map(rows, function, limit):
    rows = list(rows)
    results = [None] * len(rows)
    pending = iter(enumerate(rows))

    async def worker():
        for index, row in pending:
            results[index] = await function(row)

    tasks = [asyncio.create_task(worker()) for _ in range(min(track_limit(limit), len(rows)))]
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
