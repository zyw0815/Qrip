"""Complete, provider-owned artist release lists, not name searches (#138)."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from search_quality import CatalogPaginationError

PAGE_SIZE = 100
MAX_RELEASES = 10000
MAX_PAGES = 100


def artist_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{1,32}", value) is not None


def _name(value):
    if isinstance(value, dict):
        value = value.get("display")
    return value.strip() if isinstance(value, str) else ""


def _credit(source, ident, title):
    ident = str(ident)
    if artist_id(ident) and int(ident) and title:
        return {"source": source, "id": ident, "type": "artist", "title": title}


def apple_credits(rows, display=""):
    # A single artist reference can use the item's display name. Multiple
    # references need individual names; punctuation is also part of band names.
    if not isinstance(rows, list):
        return []
    credits = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "artists":
            continue
        attrs = row.get("attributes")
        title = _name(attrs.get("name")) if isinstance(attrs, dict) else ""
        if not title and len(rows) > 1:
            return []
        credit = _credit("apple_music", row.get("id"), title or _name(display))
        if credit:
            credits[credit["id"]] = credit
    return list(credits.values())


def qobuz_credits(item, media_type):
    """Keep the display name paired with its own ID, not the album's or a composer's."""
    for field in (("artist", "performer") if media_type == "album" else ("performer", "artist")):
        primary = item.get(field)
        title = _name(primary.get("name") if isinstance(primary, dict) else primary)
        if title:
            break
    credits = {}
    has_main = False
    artists = item.get("artists")
    for row in (artists if isinstance(artists, list) else ()):
        if not isinstance(row, dict):
            continue
        roles = row.get("roles")
        if not isinstance(roles, list) or not any(role in ("main-artist", "featured-artist") for role in roles):
            continue
        credit = _credit("qobuz", row.get("id"), _name(row.get("name")))
        if credit:
            credits[credit["id"]] = credit
            has_main |= "main-artist" in roles
    if not has_main and isinstance(primary, dict):
        credit = _credit("qobuz", primary.get("id"), title)
        if credit:
            credits = {credit["id"]: credit, **credits}
    return {"artist": title or ", ".join(c["title"] for c in credits.values()) or "Unknown",
            "artists": list(credits.values())}


def _rows(page, key):
    if not isinstance(page, dict) or not isinstance(page.get(key), list):
        raise CatalogPaginationError("Invalid artist catalog page.")
    rows = page[key]
    if any(not isinstance(row, dict) or not str(row.get("id") or "").strip() for row in rows):
        raise CatalogPaginationError("Invalid artist catalog item.")
    return rows


def _extend(unique, rows):
    previous = len(unique)
    for row in rows:
        unique.setdefault(str(row["id"]), row)
    if len(unique) > MAX_RELEASES:
        raise CatalogPaginationError("Artist catalog limit exceeded.")
    return len(unique) > previous


async def qobuz_releases(client, ident):
    # artist/get is an older album subset and lacks release types. The current
    # release list supplies provider classifications, EPs and explicit has_more.
    artist = await client.get_metadata(ident, "artist")
    if not isinstance(artist, dict) or str(artist.get("id")) != ident:
        raise CatalogPaginationError("Invalid artist catalog identity.")
    unique, offset = {}, 0
    for _ in range(MAX_PAGES):
        params = {"artist_id": ident, "release_type": "all", "limit": PAGE_SIZE,
                  "offset": offset, "track_size": 0, "sort": "release_date_by_priority"}
        config = getattr(client, "config", None)
        if config is not None:
            params["app_id"] = str(config.session.qobuz.app_id)
        status, page = await client._api_request("artist/getReleasesList", params)
        if status != 200:
            raise CatalogPaginationError("Artist releases could not be loaded.")
        rows = _rows(page, "items")
        if type(page.get("has_more")) is not bool:
            raise CatalogPaginationError("Artist catalog completion is unknown.")
        progressed = _extend(unique, rows)
        if offset and rows and not progressed:
            raise CatalogPaginationError("Artist catalog pagination repeated a page.")
        if not page["has_more"]:
            return artist, list(unique.values())
        if not rows or not progressed:
            raise CatalogPaginationError("Artist catalog pagination did not advance.")
        offset += len(rows)
    raise CatalogPaginationError("Artist catalog page limit exceeded.")


async def _apple_pages(api, ident, first, suffix):
    unique, cursors = {}, set()
    page = first
    expected_path = f"/v1/catalog/{api.storefront}/artists/{ident}/{suffix}"
    for _ in range(MAX_PAGES):
        rows = _rows(page, "data")
        if any(row.get("type") != "albums" for row in rows):
            raise CatalogPaginationError("Unexpected artist relationship resource.")
        progressed = _extend(unique, rows)
        if cursors and rows and not progressed:
            raise CatalogPaginationError("Artist catalog pagination repeated a page.")
        cursor = page.get("next")
        if cursor is None:
            return list(unique.values())
        if not isinstance(cursor, str) or not cursor or not rows or not progressed:
            raise CatalogPaginationError("Artist catalog pagination did not advance.")
        parsed = urlsplit(urljoin("https://amp-api.music.apple.com/", cursor))
        # Scope links to this artist, relationship and account storefront, not
        # just the host. Never follow a server/link error into another catalog.
        if (parsed.scheme != "https" or parsed.netloc != "amp-api.music.apple.com"
                or parsed.path != expected_path or parsed.fragment):
            raise CatalogPaginationError("Untrusted artist catalog cursor.")
        offset = parse_qs(parsed.query).get("offset", [])
        if len(offset) != 1 or not offset[0].isdigit():
            raise CatalogPaginationError("Invalid artist catalog cursor.")
        canonical = parsed.path + "?offset=" + str(int(offset[0]))
        if canonical in cursors:
            raise CatalogPaginationError("Repeated artist catalog cursor.")
        cursors.add(canonical)
        page = await api.get_extended_api_data(cursor)
    raise CatalogPaginationError("Artist catalog page limit exceeded.")


async def apple_releases(api, ident):
    raw = await api.get_artist(ident, include="albums", views="singles", limit=PAGE_SIZE)
    data = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict) or str(data[0].get("id")) != ident:
        raise CatalogPaginationError("Invalid artist catalog identity.")
    artist = data[0]
    albums = (artist.get("relationships") or {}).get("albums")
    rows = await _apple_pages(api, ident, albums, "albums")
    # Apple marks some EPs isSingle=false. Its singles view, not track count
    # or a title suffix, supplies the Singles/EP grouping (#138).
    singles = (artist.get("views") or {}).get("singles")
    single_rows = await _apple_pages(api, ident, singles, "view/singles")
    single_ids = {str(row["id"]) for row in single_rows}
    unique = {str(row["id"]): row for row in rows}
    _extend(unique, single_rows)
    return artist, [(row, "single" if str(row["id"]) in single_ids or (row.get("attributes") or {}).get("isSingle") is True
                     else "album" if type((row.get("attributes") or {}).get("isSingle")) is bool else "other")
                    for row in unique.values()]


def qobuz_release_row(row):
    """Translate the release-list schema to the existing album card schema."""
    result = dict(row)
    dates = row.get("dates") or {}
    result["release_date_original"] = dates.get("original") or row.get("release_date_original")
    audio = row.get("audio_info") or {}
    for field in ("maximum_bit_depth", "maximum_sampling_rate"):
        result[field] = audio.get(field, row.get(field))
    artist = row.get("artist") or {}
    if isinstance(artist, dict) and isinstance(artist.get("name"), dict):
        result["artist"] = {**artist, "name": artist["name"].get("display", "")}
    return result


def release_kind(value):
    value = value.lower() if isinstance(value, str) else ""
    return "single" if value in {"single", "ep", "epsingle", "ep_single", "epmini"} else "album" if value in {
        "album", "live", "compilation", "soundtrack", "bestof"} else "other"
