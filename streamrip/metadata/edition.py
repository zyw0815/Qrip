"""Shared Windows library display rules for the junhao edition (#152)."""
import re
import unicodedata

PREVIOUS_FOLDER_FORMAT = "{albumartist}/{year} - {title}{barcode}{release_type}{quality}{explicit}"
FOLDER_FORMAT = "{albumartist}/{year} - {title}{explicit}{release_type}{barcode}{quality}"
TRACK_FORMAT = "{discnumber:02d}-{tracknumber:02d} {title}"
_TRANSLATION = str.maketrans({"<": "＜", ">": "＞", ":": "：", "/": "／", "\\": "＼",
                              "|": "｜", "?": "？", "*": "＊"})
_SUFFIX = re.compile(r"\s+-\s+(Single|EP)\s*$", re.IGNORECASE)


def display_text(value):
    # Convert metadata only; slashes in a template still delimit folders.
    pieces = str(value).translate(_TRANSLATION).split('"')
    return pieces[0] + "".join(("“" if i % 2 else "”") + s for i, s in enumerate(pieces[1:], 1))


def barcode(value):
    text = str(value or "").strip()
    return text if re.fullmatch(r"[0-9]{1,18}", text) else ""


def blocked_label(value):
    if not isinstance(value, str):
        return False
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(normalized.split()) == "ume - global clearing house"


def edition_fields(title, upc, kind, explicit, depth, rate, codec, template):
    title = display_text(title or "Unknown").strip() or "Unknown"
    match = _SUFFIX.search(title)
    if match and "{release_type}" in template:
        kind = match[1]
        title = title[:match.start()].rstrip() or title
    kind = {"single": "Single", "ep": "EP"}.get(str(kind).lower())
    code = barcode(upc)
    codec = str(codec or "").lower()
    if isinstance(rate, float) and rate.is_integer():
        rate = int(rate)
    if codec in {"aac", "mp3"}:
        quality = codec.upper()
    elif isinstance(depth, (int, float)) and depth > 0 and isinstance(rate, (int, float)) and rate > 0:
        quality = f"{depth}bit／{rate}kHz"
    else:
        quality = ""
    return {"title": title, "album": title, "upc": code, "barcode": f"({code})" if code else "",
            "release_type": f" - {kind}" if kind else "", "quality": f"【{quality}】" if quality else "",
            "explicit": "Ⓔ" if explicit else ""}
