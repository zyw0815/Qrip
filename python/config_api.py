from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, model_validator
import sys
import os
import re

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

from auth import get_config, _save_settings, apple_settings, set_apple_setting

router = APIRouter()


# UI-friendly token → streamrip native key
# Folder templates: streamrip uses {albumartist} and {title} (= album name)
# File templates:   streamrip uses {artist}, {title}, {tracknumber}
def ui_to_native(template: str, kind: str) -> str:
    if kind == "folder":
        return template.replace("{artist}", "{albumartist}").replace("{album}", "{title}")
    return re.sub(r"\{track(?=[:}])", "{tracknumber", template)


def native_to_ui(template: str, kind: str) -> str:
    if kind == "folder":
        return template.replace("{albumartist}", "{artist}").replace("{title}", "{album}")
    return re.sub(r"\{tracknumber(?=[:}])", "{track", template)


# Quality: UI uses index 0-3, streamrip native values are 1-4
# (1=MP3 320, 2=16/44.1, 3=24/96, 4=24/192).
def quality_to_ui(q: int) -> int:
    return max(0, min(3, q - 1))


def quality_to_native(idx: int) -> int:
    return max(1, min(4, idx + 1))


# embed_size: UI label <-> streamrip native value
EMBED_SIZE_TO_NATIVE = {
    "Thumbnail (≈250×250)": "thumbnail",
    "Small (≈600×600)": "small",
    "Large (≈1400×1400)": "large",
    "Original": "original",
}
EMBED_SIZE_TO_UI = {v: k for k, v in EMBED_SIZE_TO_NATIVE.items()}

# The original is never resized. Only the independent UPC copy has a limit.
SAVED_WIDTH_TO_NATIVE = {
    "250": 250,
    "600": 600,
    "1400": 1400,
}
SAVED_WIDTH_TO_UI = {v: k for k, v in SAVED_WIDTH_TO_NATIVE.items()}


@router.get("/")
async def get_config_all():
    cfg = get_config()
    return {
        **{k: v for k, v in apple_settings().items() if k != "apple_connected"},
        "download_folder": cfg.session.downloads.folder,
        "max_parallel_tracks": cfg.session.downloads.max_connections,
        "quality": quality_to_ui(cfg.session.qobuz.quality),
        "folder_format": native_to_ui(cfg.session.filepaths.folder_format, "folder"),
        "track_format": native_to_ui(cfg.session.filepaths.track_format, "file"),
        "embed_cover": cfg.session.artwork.embed,
        "embed_size": EMBED_SIZE_TO_UI.get(
            cfg.session.artwork.embed_size, cfg.session.artwork.embed_size
        ),
        "save_artwork": cfg.session.artwork.save_artwork,
        "saved_max_width": SAVED_WIDTH_TO_UI.get(
            cfg.session.artwork.saved_max_width, str(cfg.session.artwork.saved_max_width)
        ),
    }


class UpdateConfigRequest(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def validate_parallel_count(cls, data):
        if isinstance(data, dict) and data.get("key") == "max_parallel_tracks":
            value = data.get("value")
            if type(value) is not int or not 1 <= value <= 5:
                raise ValueError("Parallel track count must be an integer from 1 to 5")
        return data

    key: str
    value: str | int | bool


@router.post("/update")
async def update_config(req: UpdateConfigRequest):
    cfg = get_config()
    value = req.value
    if req.key in ("apple_quality", "apple_flac"):
        try:
            set_apple_setting(req.key, value)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"status": "ok"}
    if req.key in ("folder_format", "track_format"):
        from naming_templates import validate_template
        try:
            validate_template(value, "folder" if req.key == "folder_format" else "file")
        except (ValueError, TypeError):
            raise HTTPException(422, {"code": "invalid_template"}) from None
    if req.key == "folder_format" and isinstance(value, str):
        value = ui_to_native(value, "folder")
    elif req.key == "track_format" and isinstance(value, str):
        value = ui_to_native(value, "file")
    elif req.key == "quality" and isinstance(value, int):
        value = quality_to_native(value)
    elif req.key == "embed_size" and isinstance(value, str):
        value = EMBED_SIZE_TO_NATIVE.get(value, value)
    elif req.key == "saved_max_width":
        if str(value) not in SAVED_WIDTH_TO_NATIVE:
            raise HTTPException(status_code=422, detail={"code": "invalid_cover_size"})
        value = SAVED_WIDTH_TO_NATIVE[str(value)]
    path_map = {
        "download_folder": ("downloads", "folder"),
        "max_parallel_tracks": ("downloads", "max_connections"),
        "quality": ("qobuz", "quality"),
        "folder_format": ("filepaths", "folder_format"),
        "track_format": ("filepaths", "track_format"),
        "embed_cover": ("artwork", "embed"),
        "embed_size": ("artwork", "embed_size"),
        "save_artwork": ("artwork", "save_artwork"),
        "saved_max_width": ("artwork", "saved_max_width"),
    }
    if req.key in path_map:
        section, field = path_map[req.key]
        section_obj = getattr(cfg.session, section)
        previous = getattr(section_obj, field)
        setattr(section_obj, field, value)
        try:
            _save_settings(cfg)
        except Exception:
            setattr(section_obj, field, previous)
            raise HTTPException(500, {"code": "settings_save_failed"}) from None
        if req.key == "max_parallel_tracks":
            from download import update_parallel_limit
            update_parallel_limit(value)
    return {"status": "ok"}
