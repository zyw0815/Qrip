from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Literal
import logging
import re
import sys
import os
import asyncio

# streamrip is vendored inside the Qrip repo (../streamrip). Use it when
# present so source runs are self-contained; fall back to the dev machine
# path when running from a bare checkout.
# Packaged builds (PyInstaller): the vendored modules are embedded in the
# binary — insert NOTHING here, or the dev-machine fallback below could
# shadow them with an unrelated streamrip checkout (issue #70).
_HERE = os.path.dirname(os.path.abspath(__file__))
if not getattr(sys, "frozen", False):
    _QRIP_ROOT = os.path.normpath(os.path.join(_HERE, ".."))
    # sys.path entries are search roots: importing "streamrip" looks for
    # <root>/streamrip/__init__.py, so the Qrip repo root is the entry.
    if os.path.isdir(os.path.join(_QRIP_ROOT, "streamrip", "client")):
        STREAMRIP_PATH = _QRIP_ROOT
    else:
        STREAMRIP_PATH = os.path.expanduser("~/Study/MyProject/streamrip")
    sys.path.insert(0, STREAMRIP_PATH)

from streamrip.metadata.search_results import (
    SearchResults, AlbumSummary, TrackSummary, PlaylistSummary, ArtistSummary,
)
from streamrip.metadata.util import qobuz_release_date
from auth import qobuz_client
from artist_catalog import qobuz_credits
from search_quality import catalog_quality, complete_collection, quality_result, CatalogPaginationError

logger = logging.getLogger(__name__)

router = APIRouter()


class SearchRequest(BaseModel):
    query: str
    media_type: str = "album"
    offset: int = 0
    source: Literal["qobuz", "apple_music"] = "qobuz"


class ResolveRequest(BaseModel):
    url: str


PAGE_SIZE = 20


def item_to_dict(item: dict, media_type: str) -> dict:
    """Convert a Qobuz API item dict to a frontend-friendly result."""
    result = {
        "id": str(item.get("id", "")),
        "type": media_type, "source": "qobuz",
    }
    if media_type == "album":
        title = (item.get("title") or "").strip()
        version = (item.get("version") or "").strip()
        result["title"] = title + (" (" + version + ")" if version else "")
        result.update(qobuz_credits(item, media_type))
        # Share the selected-edition date with folder naming (#136), including
        # arithmetic-only pre-1970 handling for Windows.
        result["year"] = qobuz_release_date(item) or ""
        result["tracks_count"] = item.get("tracks_count") or item.get("media_count") or 0
        result["duration"] = item.get("duration", 0)
        label_obj = item.get("label") or {}
        result["label"] = label_obj.get("name", "") if isinstance(label_obj, dict) else str(label_obj or "")
        image = item.get("image", {}) or {}
        result["cover"] = image.get("large") or image.get("small") or ""
        result["bit_depth"] = item.get("maximum_bit_depth")
        result["sampling_rate"] = item.get("maximum_sampling_rate")
    elif media_type == "track":
        result["title"] = item.get("title", "Unknown")
        result.update(qobuz_credits(item, media_type))
        result["duration"] = item.get("duration", 0)
        album = item.get("album", {}) or {}
        result["album_title"] = album.get("title", "")
        image = album.get("image", {}) or {}
        result["cover"] = image.get("large") or image.get("small") or ""
        result["bit_depth"] = item.get("maximum_bit_depth")
        result["sampling_rate"] = item.get("maximum_sampling_rate")
    elif media_type == "playlist":
        result["title"] = item.get("name", "Unknown")
        result["artist"] = item.get("owner", {}).get("name", "Qobuz")
        result["tracks_count"] = item.get("tracks_count", 0)
        result["duration"] = item.get("duration", 0)
        images = item.get("images", []) or []
        result["cover"] = images[0] if images else ""
        result["bit_depth"] = None
        result["sampling_rate"] = None
    elif media_type == "artist":
        image = item.get("image") or {}
        name = item.get("name") or ""
        result.update(title=name.get("display", "") if isinstance(name, dict) else name,
            artist="", cover=image.get("large") or item.get("picture") or "",
            albums_count=item.get("albums_count"), bit_depth=None, sampling_rate=None)
    return result


@router.post("/query")
async def search(req: SearchRequest):
    if req.source == "apple_music":
        from apple_integration import get_provider, safe_http_error
        try:
            return await get_provider().search(req.query, req.media_type, req.offset)
        except Exception as exc:
            raise safe_http_error(exc) from None
    async with qobuz_client() as client:
        # limit=PAGE_SIZE + offset asks Qobuz for exactly this page — no need
        # to re-fetch every earlier page (and it keeps working past Qobuz's
        # 500-result cap, which broke "load more" on big searches).
        resp = await client.search(req.media_type, req.query, limit=PAGE_SIZE, offset=req.offset)

    # client.search() returns a list of PAGE dicts, each shaped like
    # {"albums": {"items": [...], "total": N, ...}}
    key = req.media_type + "s"
    items = []
    total = 0
    if isinstance(resp, list):
        for page in resp:
            if isinstance(page, dict):
                items.extend(page.get(key, {}).get("items", []))
        if resp and isinstance(resp[0], dict):
            total = resp[0].get(key, {}).get("total", 0)
    elif isinstance(resp, dict):
        items = resp.get(key, {}).get("items", [])
        total = resp.get(key, {}).get("total", 0)

    # Convert per item: a single malformed entry must not fail the whole
    # search. One album with a pre-1970 release date used to 500 the entire
    # request and drop every other result with it (issue #79).
    results = []
    for item in items:
        try:
            results.append(item_to_dict(item, req.media_type))
        except Exception:
            logger.warning(
                "Skipped a %s result that could not be parsed (id=%s)",
                req.media_type,
                item.get("id") if isinstance(item, dict) else None,
                exc_info=True,
            )
    # Relevance boost: items whose title contains the query term first
    if req.media_type == "track" and results:
        q = req.query.lower()
        results.sort(
            key=lambda r: 0 if q in r.get("title", "").lower() else 1
        )
    from streamrip.metadata.edition import blocked_label
    visible = [row for row in results if not blocked_label(row.get("label"))]
    if len(visible) != len(items) and req.media_type == "album":
        cursor = req.offset + len(items)
        return {"results": visible, "total": total, "total_is_estimate": True,
                "next_offset": cursor, "has_more": bool(items) and cursor < total}
    return {"results": results, "total": total}


@router.get("/item-artists/{item_id}")
async def get_item_artists(item_id: str, media_type: Literal["track", "album"],
                           source: Literal["qobuz", "apple_music"]):
    """Resolve missing credits only on click; never search by display name (#167)."""
    valid_id = r"[a-zA-Z0-9]{1,512}" if source == "qobuz" and media_type == "album" else r"[0-9]{1,32}"
    if not re.fullmatch(valid_id, item_id):
        raise HTTPException(422, {"code": "invalid_id", "message": "Invalid catalog identifier."})
    try:
        async with asyncio.timeout(20):
            if source == "apple_music":
                from apple_integration import get_provider
                artists = await get_provider().item_artists(item_id, media_type)
            else:
                async with qobuz_client() as client:
                    item = await client.get_metadata(item_id, media_type)
                if not isinstance(item, dict) or str(item.get("id")) != item_id:
                    raise CatalogPaginationError("Mismatched catalog item.")
                artists = qobuz_credits(item, media_type)["artists"]
            return {"artists": artists}
    except HTTPException:
        raise
    except TimeoutError:
        raise HTTPException(504, {"code": "artist_lookup_timeout"}) from None
    except Exception:
        raise HTTPException(502, {"code": "artist_lookup_failed"}) from None


@router.get("/artist/{ident}")
async def get_artist_releases(ident: str, source: Literal["qobuz", "apple_music"] = "qobuz"):
    from artist_catalog import artist_id, qobuz_releases, qobuz_release_row, release_kind
    if not artist_id(ident):
        raise HTTPException(422, {"code": "invalid_artist", "message": "Invalid artist identifier."})
    try:
        async with asyncio.timeout(90):
            if source == "apple_music":
                from apple_integration import get_provider, safe_http_error
                try:
                    return await get_provider().artist_releases(ident)
                except CatalogPaginationError:
                    raise
                except Exception as error:
                    raise safe_http_error(error) from None
            async with qobuz_client() as client:
                artist, rows = await qobuz_releases(client, ident)
            results = [{**item_to_dict(qobuz_release_row(row), "album"),
                        "release_type": release_kind(row.get("release_type"))} for row in rows]
            from streamrip.metadata.edition import blocked_label
            results = [row for row in results if not blocked_label(row.get("label"))]
            return {"artist": item_to_dict(artist, "artist"), "results": results,
                    "total": len(results), "complete": True}
    except CatalogPaginationError:
        raise HTTPException(502, {"code": "artist_catalog_incomplete", "message": "The full artist release list could not be loaded."}) from None
    except TimeoutError:
        raise HTTPException(504, {"code": "artist_catalog_timeout", "message": "The artist release list timed out."}) from None


@router.get("/tracks/{item_id}")
async def get_album_tracks(item_id: str, media_type: Literal["album", "playlist"] | None = None,
                           source: Literal["qobuz", "apple_music"] = "qobuz"):
    """Fetch the track list for an album or playlist."""
    if source == "apple_music":
        from apple_integration import get_provider, safe_http_error
        try:
            return await get_provider().tracks(item_id, media_type or "album")
        except Exception as exc:
            raise safe_http_error(exc) from None
    async with qobuz_client() as client:
        if media_type is not None:
            resp = await client.get_metadata(item_id, media_type)
        else:
            # Keep the original lookup for callers without a media type.
            try:
                resp = await client.get_metadata(item_id, "album")
            except Exception:
                try:
                    resp = await client.get_metadata(item_id, "playlist")
                except Exception as e:
                    raise HTTPException(500, str(e))

        try:
            _, items = await complete_collection(client, item_id, media_type or ("playlist" if "name" in resp and "title" not in resp else "album"), first=resp)
        except CatalogPaginationError:
            raise HTTPException(502, {"code": "catalog_incomplete", "message": "The complete collection could not be loaded."}) from None

    tracks = []
    for track in items:
        tracks.append({"id": str(track.get("id", "")), "title": track.get("title", "Unknown"),
            **qobuz_credits(track, "track"),
            "source": "qobuz", **catalog_quality(track)})
    return {"tracks": tracks}


class QualityRequest(BaseModel):
    item_id: str = Field(min_length=1, max_length=512)
    media_type: Literal["track", "album", "playlist"]
    source: Literal["qobuz", "apple_music"] = "qobuz"


@router.post("/quality")
async def get_quality(req: QualityRequest):
    if req.source == "apple_music":
        from apple_integration import get_provider, safe_http_error
        try:
            return await get_provider().quality(req.item_id, req.media_type)
        except Exception as exc:
            raise safe_http_error(exc) from None
    async with qobuz_client() as client:
        metadata = await client.get_metadata(req.item_id, req.media_type)
        if req.media_type == "track":
            return quality_result(req.item_id, req.media_type, metadata)
        try:
            metadata, tracks = await complete_collection(client, req.item_id, req.media_type, first=metadata)
        except CatalogPaginationError:
            raise HTTPException(502, {"code": "catalog_incomplete", "message": "The complete collection could not be loaded."}) from None
        return quality_result(req.item_id, req.media_type, metadata, tracks)


@router.post("/resolve")
async def resolve(req: ResolveRequest):
    """Parse a provider URL and return metadata without arbitrary URL fetches."""
    from urllib.parse import urlparse
    parsed = urlparse(req.url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password or host not in (
        "music.apple.com", "beta.music.apple.com", "qobuz.com", "www.qobuz.com",
        "play.qobuz.com", "open.qobuz.com",
    ):
        raise HTTPException(400, {"code": "invalid_url", "message": "Enter a Qobuz or Apple Music web link."})
    if host in ("music.apple.com", "beta.music.apple.com"):
        from apple_integration import get_provider, safe_http_error
        try:
            return await get_provider().resolve(req.url.strip())
        except Exception as exc:
            raise safe_http_error(exc) from None
    async with qobuz_client() as client:
        url = req.url.strip()
        if "/track/" in url:
            media_type, item_id = "track", url.split("/track/")[1].split("?")[0]
        elif "/album/" in url:
            media_type, item_id = "album", url.split("/album/")[1].split("?")[0]
        elif "/playlist/" in url:
            media_type, item_id = "playlist", url.split("/playlist/")[1].split("?")[0]
        elif "/artist/" in url:
            media_type, item_id = "artist", url.split("/artist/")[1].split("?")[0]
        else:
            raise HTTPException(400, {"code": "invalid_url", "message": "Unsupported music link."})

        try:
            resp = await client.get_metadata(item_id, media_type)
            return {"type": media_type, "data": item_to_dict(resp, media_type)}
        except Exception as e:
            raise HTTPException(500, str(e))
