from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from contextlib import asynccontextmanager
import sys
import os
import json
import re
from typing import Literal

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

from streamrip.config import Config
import click

router = APIRouter()
_config: Config | None = None
_logged_in = False
_qobuz_label = ""

# Dev mode: skip login for browser development. Set QRIP_DEV=0 to require real auth.
_DEV_MODE = os.environ.get("QRIP_DEV", "0") == "1"

# Persist credentials in Qrip's own config file so they survive restarts
_DATA_DIR = os.path.expanduser(os.environ.get("QRIP_DATA_DIR", click.get_app_dir("Qrip")))
_QRIP_CONFIG_PATH = os.path.join(_DATA_DIR, "credentials.toml")
# Settings also live in Qrip's app dir — streamrip's own config machinery is
# never saved, so Qrip keeps its own file.
_QRIP_SETTINGS_PATH = os.path.join(_DATA_DIR, "settings.toml")

# Settings key -> (streamrip config section, field). Values are stored in
# streamrip's native format (quality 1-4, embed_size "large" etc.).
SETTINGS_FIELDS = {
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


# Only the edition-specific library preferences get their own keys. The app
# identity, credentials, destination, account settings and runtime stay shared.
_EDITION_FIELDS = {"folder_format", "track_format", "save_artwork", "saved_max_width"}


# Qrip owns these provider preferences; streamrip ConfigData is slotted (#101).
_APPLE_DEFAULTS = {"apple_quality": 2, "apple_flac": False, "apple_connected": False,
                   "apple_account": "", "apple_logout_pending": False}
_apple_settings = dict(_APPLE_DEFAULTS)


def apple_settings() -> dict:
    get_config()
    # Download settings and config exports must not carry personal identifiers.
    return {k: _apple_settings.get(k, _APPLE_DEFAULTS[k]) for k in ("apple_connected", "apple_quality", "apple_flac")}


def apple_account_label():
    get_config()
    return _identifier(_apple_settings.get("apple_account"), phone=True)


def apple_logout_pending():
    get_config()
    return _apple_settings.get("apple_logout_pending") is True


def _identifier(value, *, phone=False):
    if not isinstance(value, str) or not 1 <= len(value) <= 320 or not value.isprintable():
        return ""
    if re.fullmatch(r"[^@\s]+@[^@\s]+", value):
        return value
    if phone and re.fullmatch(r"\+?[0-9][0-9() -]{4,29}", value):
        return value
    return ""


def _qobuz_identity(email, user_id):
    if name := _identifier(email) or _identifier(user_id):
        return name
    return f"ID: {user_id}" if re.fullmatch(r"[0-9]{1,24}", str(user_id)) else ""


def set_apple_setting(key, value):
    cfg = get_config()
    if key not in _APPLE_DEFAULTS:
        raise ValueError("Unknown Apple Music setting")
    if key == "apple_account":
        value = _identifier(value, phone=True)
    elif key == "apple_quality":
        if type(value) is not int or not 0 <= value <= 3:
            raise ValueError("Apple quality must be 0, 1, 2, or 3 (AAC)")
    elif type(value) is not bool:
        raise ValueError("Apple Music switches must be boolean")
    if key == "apple_flac" and value and _apple_settings["apple_quality"] == 3:
        raise ValueError("Select an ALAC quality before enabling FLAC conversion")
    before = dict(_apple_settings)
    _apple_settings[key] = value
    if key == "apple_quality" and value == 3:
        _apple_settings["apple_flac"] = False
    if key == "apple_logout_pending" and value:
        _apple_settings.update(apple_connected=False, apple_account="")
    if key == "apple_connected":
        _apple_settings["apple_logout_pending"] = False
        if not value:
            _apple_settings["apple_account"] = ""
    try:
        _save_settings(cfg)
    except Exception:
        _apple_settings.update(before)
        raise


def _toml_scalar(value) -> str:
    """Render a Python value as a TOML scalar (strings via JSON escaping)."""
    if isinstance(value, str):
        return json.dumps(value)
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


def _save_settings(cfg: Config):
    """Write the current settings to Qrip's settings.toml."""
    os.makedirs(os.path.dirname(_QRIP_SETTINGS_PATH), exist_ok=True)
    import tomllib
    lines = ["[settings]"]
    # Leave the public templates usable on downgrade; they cannot parse the
    # edition-only placeholders. Never replace a working public naming preset.
    try:
        with open(_QRIP_SETTINGS_PATH, "rb") as source:
            original = tomllib.load(source).get("settings", {})
    except (OSError, ValueError):
        original = {}
    if not isinstance(original, dict):
        original = {}
    private = ["folder_format_version = 2"]
    for key, (section, field) in SETTINGS_FIELDS.items():
        v = getattr(getattr(cfg.session, section), field)
        if key in _EDITION_FIELDS:
            private.append(f"{key} = {_toml_scalar(v)}")
            if type(original.get(key)) is not type(v):
                continue
            v = original[key]
        lines.append(f"{key} = {_toml_scalar(v)}")
    for key, value in _apple_settings.items():
        lines.append(f"{key} = {_toml_scalar(value)}")
    lines.extend(["", "[junhao]", *private])
    # Atomic replacement keeps a crash from truncating either provider settings.
    import tempfile
    fd, temp = tempfile.mkstemp(prefix=".settings-", dir=os.path.dirname(_QRIP_SETTINGS_PATH))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(temp, _QRIP_SETTINGS_PATH)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _load_settings(cfg: Config):
    """Overlay settings.toml onto the config. Missing file -> no-op."""
    if not os.path.exists(_QRIP_SETTINGS_PATH):
        return
    import tomllib
    with open(_QRIP_SETTINGS_PATH, "rb") as f:
        data = tomllib.load(f)
    settings = data.get("settings", {})
    for key, default in _APPLE_DEFAULTS.items():
        value = settings.get(key, default)
        if type(value) is type(default) and (key != "apple_quality" or 0 <= value <= 3):
            _apple_settings[key] = value
    if _apple_settings["apple_quality"] == 3:
        _apple_settings["apple_flac"] = False
    for key, (section, field) in SETTINGS_FIELDS.items():
        section_settings = data.get("junhao", {}) if key in _EDITION_FIELDS else settings
        if isinstance(section_settings, dict) and key in section_settings:
            value = section_settings[key]
            if key == "max_parallel_tracks":
                from parallel_downloads import track_limit
                value = track_limit(value)
            if key == "folder_format" and "folder_format_version" not in section_settings:
                # Migrate only the original preset; a later custom choice can
                # intentionally restore that order. Persist on the next save.
                from streamrip.metadata.edition import FOLDER_FORMAT, PREVIOUS_FOLDER_FORMAT
                if value == PREVIOUS_FOLDER_FORMAT:
                    value = FOLDER_FORMAT
            if key in ("folder_format", "track_format"):
                from naming_templates import migrate_preset, validate_template
                try:
                    value = validate_template(migrate_preset(key, value), "folder" if key == "folder_format" else "file")
                except ValueError:
                    continue
            if key == "saved_max_width" and (type(value) is not int or value not in (250, 600, 1400)):
                continue
            if key == "save_artwork" and type(value) is not bool:
                continue
            setattr(getattr(cfg.session, section), field, value)


class TokenLoginRequest(BaseModel):
    token: str


class GoogleLoginRequest(BaseModel):
    user_id: str
    token: str


def _save_credentials(cfg: Config, email=""):
    """Write login credentials to Qrip's config file."""
    os.makedirs(os.path.dirname(_QRIP_CONFIG_PATH), exist_ok=True)
    c = cfg.session.qobuz
    with open(_QRIP_CONFIG_PATH, "w") as f:
        f.write("[qobuz]\n")
        if _identifier(email):
            f.write(f'account_email = {_toml_scalar(email)}\n')
        f.write(f'email_or_userid = "{c.email_or_userid}"\n')
        f.write(f'password_or_token = "{c.password_or_token}"\n')
        f.write(f'use_auth_token = {"true" if c.use_auth_token else "false"}\n')
        f.write(f'app_id = "{c.app_id}"\n')
        if c.secrets:
            f.write(f'secrets = {c.secrets}\n')


def _load_saved_credentials(cfg: Config) -> bool:
    """Load credentials from Qrip's config file. Returns True if found."""
    if not os.path.exists(_QRIP_CONFIG_PATH):
        return False
    import tomllib
    with open(_QRIP_CONFIG_PATH, "rb") as f:
        data = tomllib.load(f)
    global _qobuz_label
    q = data.get("qobuz", {})
    c = cfg.session.qobuz
    c.email_or_userid = q.get("email_or_userid", "")
    c.password_or_token = q.get("password_or_token", "")
    c.use_auth_token = q.get("use_auth_token", False)
    c.app_id = q.get("app_id", "")
    c.secrets = q.get("secrets", [])
    _qobuz_label = _qobuz_identity(q.get("account_email"), c.email_or_userid)
    return bool(c.email_or_userid and c.password_or_token)


def get_config() -> Config:
    global _config, _logged_in, _qobuz_label
    if _config is None:
        _qobuz_label = ""
        _apple_settings.clear()
        _apple_settings.update(_APPLE_DEFAULTS)
        _config = Config.defaults()
        # Qrip's own defaults (overriding streamrip's blank template values)
        # Note: stored with streamrip's native format keys
        #   folder: {albumartist} = artist, {title} = album name
        #   file:   {artist}, {title}, {tracknumber}
        s = _config.session
        s.downloads.max_connections = 1
        from streamrip.metadata.edition import FOLDER_FORMAT, TRACK_FORMAT
        s.filepaths.folder_format = FOLDER_FORMAT
        s.filepaths.track_format = TRACK_FORMAT
        s.filepaths.add_singles_to_folder = True
        s.downloads.disc_subdirectories = False
        s.artwork.save_artwork = True
        s.artwork.saved_max_width = 1400
        if not s.downloads.folder:
            s.downloads.folder = os.path.expanduser("~/Music/Qrip")
        try:
            if _load_saved_credentials(_config):
                _logged_in = True
        except Exception:
            # A corrupt/partial credentials file must not break /auth/status
            # (a 500 makes the frontend treat the backend as unavailable and
            # give up) — treat it as "not logged in" instead.
            _logged_in = False
        try:
            _load_settings(_config)
        except Exception:
            # Same policy as credentials: a corrupt settings file just
            # means defaults for this run.
            pass
    return _config


async def close_client(client) -> None:
    """Close a QobuzClient's aiohttp session.

    streamrip opens the session in login() and never closes it, so every
    request leaked a session plus its pooled connections — the backend log
    filled up with "Unclosed client session" (issue #77).
    """
    session = getattr(client, "session", None)
    if session is not None and not session.closed:
        await session.close()


@asynccontextmanager
async def qobuz_client():
    """A logged-in QobuzClient whose session is closed on every exit path."""
    from streamrip.client.qobuz import QobuzClient

    client = QobuzClient(get_config())
    try:
        await client.login()
        yield client
    finally:
        await close_client(client)


@router.get("/status")
async def auth_status():
    # Trigger credential loading from disk if not yet initialized
    get_config()
    from apple_integration import apple_status, apple_restore_status
    apple = await apple_status()
    qobuz = {"authenticated": _logged_in or _DEV_MODE}
    restore = apple_restore_status(authenticated=apple["authenticated"],
        session_recovery_required=apple.get("session_recovery_required") is True)
    from apple_session_lifecycle import account_status
    account_status(apple, restore)
    # Only the capability-protected desktop status response can show identities.
    if os.environ.get("QRIP_API_TOKEN"):
        if _logged_in and _qobuz_label:
            qobuz["account_label"] = _qobuz_label
        if apple.get("authenticated") and _apple_settings.get("apple_connected"):
            label = apple_account_label()
            if label:
                apple = {**apple, "account_label": label}
    return {"authenticated": qobuz["authenticated"] or apple["authenticated"],
            "providers": {"qobuz": qobuz, "apple_music": apple},
            "apple_restore": restore}


@router.post("/login/token")
async def login_token(req: TokenLoginRequest):
    global _logged_in, _qobuz_label
    cfg = get_config()
    cfg.session.qobuz.password_or_token = req.token
    cfg.session.qobuz.use_auth_token = True

    from streamrip.client.qobuz import QobuzClient

    client = QobuzClient(cfg)
    try:
        await client.login()
    except Exception as e:
        raise HTTPException(401, {"code": "qobuz_authentication_failed", "message": "Qobuz sign-in could not be completed."}) from None
    finally:
        await close_client(client)
    email = _identifier(getattr(client, "account_email", ""))
    _save_credentials(cfg, email)
    _qobuz_label = _qobuz_identity(email, cfg.session.qobuz.email_or_userid)
    _logged_in = True
    return {"status": "ok"}


@router.post("/login/google")
async def login_google(req: GoogleLoginRequest):
    """Called by Electron after OAuth flow captures token + user_id from localStorage."""
    global _logged_in, _qobuz_label
    cfg = get_config()
    cfg.session.qobuz.email_or_userid = req.user_id
    cfg.session.qobuz.password_or_token = req.token
    cfg.session.qobuz.use_auth_token = True

    from streamrip.client.qobuz import QobuzClient

    client = QobuzClient(cfg)
    try:
        await client.login()
    except Exception as e:
        raise HTTPException(401, {"code": "qobuz_authentication_failed", "message": "Qobuz sign-in could not be completed."}) from None
    finally:
        await close_client(client)
    email = _identifier(getattr(client, "account_email", ""))
    _save_credentials(cfg, email)
    _qobuz_label = _qobuz_identity(email, cfg.session.qobuz.email_or_userid)
    _logged_in = True
    return {"status": "ok"}


@router.post("/logout")
async def logout(source: Literal["qobuz", "apple_music"] = "qobuz"):
    if source == "apple_music":
        from apple_integration import logout_apple
        return await logout_apple()
    global _logged_in, _config, _qobuz_label
    _qobuz_label = ""
    _logged_in = False
    # Drop the in-memory config as well. app_id/secrets live on it, and
    # QobuzClient.login only re-fetches them when *both* are empty — keeping
    # the singleton made a re-login reuse stale values and skip the spoofer,
    # so logging out and back in could not recover from bad ones (issue #77).
    _config = None
    # Clear saved credentials
    try:
        os.remove(_QRIP_CONFIG_PATH)
    except FileNotFoundError:
        pass
    return {"status": "logged_out"}
