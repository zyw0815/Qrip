"""Catalog-only Qobuz quality and complete collection pagination (#101)."""
from __future__ import annotations

import math


PAGE_SIZE = 500
MAX_TRACKS = 20000


class CatalogPaginationError(RuntimeError):
    pass


def catalog_quality(item):
    """Only this record's declared maximum; never borrow an album's specs."""
    bits = item.get("maximum_bit_depth")
    rate = item.get("maximum_sampling_rate")
    if type(bits) not in (int, float) or not math.isfinite(bits) or bits <= 0 or bits > 64:
        bits = None
    else:
        bits = int(bits) if int(bits) == bits else None
    if type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0:
        rate = None
    else:
        rate = float(rate) / 1000 if rate >= 1000 else float(rate)
        if rate > 1536:
            rate = None
    status = ("unavailable" if item.get("streamable") is False else
              "complete" if bits and rate else "partial" if bits or rate else "unknown")
    return {"bit_depth": bits, "sampling_rate": rate, "quality_status": status}


def _track_page(response):
    tracks = response.get("tracks")
    if isinstance(tracks, list):
        return tracks, None
    if isinstance(tracks, dict):
        items = tracks.get("items")
        total = tracks.get("total", response.get("tracks_count"))
        return items if isinstance(items, list) else [], total if type(total) is int and total >= 0 else None
    return [], None


async def complete_collection(client, item_id, media_type, *, first=None):
    """Read every catalog page, preserving repeated playlist occurrences."""
    response = await client.get_metadata(item_id, media_type) if first is None else first
    items, total = _track_page(response)
    items = list(items)
    total = total if total is not None else response.get("tracks_count")
    total = total if type(total) is int and total >= 0 else None
    seen_pages = set()
    while (total is not None and len(items) < total) or (total is None and len(items) and len(items) % PAGE_SIZE == 0):
        if len(items) >= MAX_TRACKS or (total is not None and total > MAX_TRACKS):
            raise CatalogPaginationError("The collection exceeds the supported catalog limit.")
        fingerprint = tuple((str(row.get("id", "")), str(row.get("playlist_track_id", ""))) for row in items[-PAGE_SIZE:])
        seen_pages.add(fingerprint)
        params = {f"{media_type}_id": str(item_id), "limit": PAGE_SIZE, "offset": len(items)}
        if media_type == "playlist":
            params["extra"] = "tracks"
        config = getattr(client, "config", None)
        if config is not None:
            params["app_id"] = str(config.session.qobuz.app_id)
        status, next_response = await client._api_request(f"{media_type}/get", params)
        if status != 200:
            raise CatalogPaginationError("The next collection page could not be loaded.")
        page, next_total = _track_page(next_response)
        if not page:
            if total is not None and len(items) < total:
                raise CatalogPaginationError("The catalog returned an incomplete collection.")
            break
        reported_offset = next_response.get("tracks", {}).get("offset") if isinstance(next_response.get("tracks"), dict) else None
        if type(reported_offset) is int and reported_offset != len(items):
            raise CatalogPaginationError("The catalog returned an unexpected collection offset.")
        # Compare pages, not IDs: duplicate tracks inside a playlist are valid.
        page_fingerprint = tuple((str(row.get("id", "")), str(row.get("playlist_track_id", ""))) for row in page)
        if reported_offset is None and page_fingerprint in seen_pages:
            raise CatalogPaginationError("The catalog did not advance its collection page.")
        items.extend(page)
        if len(items) > MAX_TRACKS:
            raise CatalogPaginationError("The collection exceeds the supported catalog limit.")
        if next_total is not None:
            total = max(total or 0, next_total)
        if total is None and len(page) < PAGE_SIZE:
            break
    return response, items


def quality_result(item_id, media_type, metadata, tracks=None):
    if media_type == "track":
        row = {"id": str(item_id), **catalog_quality(metadata)}
        return {"id": str(item_id), "source": "qobuz", "type": media_type, **catalog_quality(metadata),
                "checked_tracks": int(row["quality_status"] in ("complete", "unavailable")),
                "total_tracks": 1, "tracks": [row]}
    rows = [{"id": str(track.get("id", "")), **catalog_quality(track)} for track in (tracks or [])]
    checked = sum(row["quality_status"] in ("complete", "unavailable") for row in rows)
    declared = catalog_quality(metadata)
    known = [row for row in rows if row["quality_status"] == "complete"]
    # A top-level catalog maximum is authoritative for this collection. When
    # absent, select a real track's pair rather than combine independent maxima.
    if declared["quality_status"] != "complete" and known:
        best = max(known, key=lambda row: (row["bit_depth"], row["sampling_rate"]))
        declared = {key: best[key] for key in ("bit_depth", "sampling_rate")}
    status = ("complete" if rows and checked == len(rows) else
              "partial" if known or declared.get("bit_depth") or declared.get("sampling_rate") else "unknown")
    if rows and all(row["quality_status"] == "unavailable" for row in rows):
        status = "unavailable"
    return {"id": str(item_id), "source": "qobuz", "type": media_type,
            "bit_depth": declared.get("bit_depth"), "sampling_rate": declared.get("sampling_rate"),
            "quality_status": status, "checked_tracks": checked, "total_tracks": len(rows), "tracks": rows}
