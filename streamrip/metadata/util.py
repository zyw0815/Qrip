import functools
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Type, TypeVar


def get_album_track_ids(source: str, resp) -> list[str]:
    tracklist = resp["tracks"]
    if source == "qobuz":
        tracklist = tracklist["items"]
    return [track["id"] for track in tracklist]


def safe_get(dictionary, *keys, default=None):
    return functools.reduce(
        lambda d, key: d.get(key, default) if isinstance(d, dict) else default,
        keys,
        dictionary,
    )


T = TypeVar("T")


def typed(thing, expected_type: Type[T]) -> T:
    assert isinstance(thing, expected_type)
    return thing


class FilenameTrackNumber(int):
    """Pad only rendered filenames, never the numeric audio tag (#150)."""
    def __format__(self, spec):
        return int.__format__(self, spec or "02d")

    def __str__(self):
        return format(self, "")


def sampling_rate_for_path(value: int | float | None) -> int | float | str:
    # Only drop the redundant integer fraction; :g would round valid decimal
    # rates to six significant digits. Keep the actual metadata unchanged (#146).
    if not value:
        return "Unknown"
    return int(value) if isinstance(value, float) and value.is_integer() else value


def get_quality_id(
    bit_depth: Optional[int],
    sampling_rate: Optional[int | float],
) -> int:
    """Get the universal quality id from bit depth and sampling rate.

    :param bit_depth:
    :type bit_depth: Optional[int]
    :param sampling_rate: In kHz
    :type sampling_rate: Optional[int]
    """
    # XXX: Should `0` quality be supported?
    if bit_depth is None or sampling_rate is None:  # is lossy
        return 1

    if bit_depth == 16:
        return 2

    if bit_depth == 24:
        if sampling_rate <= 96:
            return 3

        return 4

    raise Exception(f"Invalid {bit_depth = }")


def disc_number(value) -> int:
    return value if type(value) is int and 0 < value <= 10000 else 1


def qobuz_release_date(resp: dict) -> str | None:
    """Use the selected edition's catalog date, as shown in Qrip (#136)."""
    # Prefer calendar dates: released_at can be midnight in the label's time
    # zone and fall on the previous UTC day (even year) (#136).
    for value in (resp.get("release_date_original"), resp.get("release_date"), resp.get("released_at")):
        # Arithmetic avoids Windows CRT failures for pre-1970 dates (#v0.4.2).
        if type(value) in (int, float):
            try:
                d = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=int(value))
                return f"{d.year:04d}-{d.month:02d}-{d.day:02d}"
            except (OverflowError, ValueError, OSError):
                continue
        if isinstance(value, str):
            try:
                return date.fromisoformat(value).isoformat()
            except ValueError:
                pass
    return None
