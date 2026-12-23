"""Pure timer logic and storage for Simple Timer.

This module deliberately has no GTK imports so it can be unit-tested
without a display server.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

MAX_HOURS = 999
MAX_SECONDS = MAX_HOURS * 3600 + 59 * 60 + 59
MAX_NAME_LENGTH = 40
DATA_FILE_NAME = "timers.json"

OVERLAY_SIZES = ("compact", "medium", "large")
DEFAULT_OVERLAY_SIZE = "medium"
SETTINGS_FILE_NAME = "settings.json"


def split_duration(seconds: int) -> tuple[int, int, int]:
    """Return (hours, minutes, seconds) for a non-negative duration."""
    seconds = int(seconds)
    if seconds < 0:
        raise ValueError("Duration cannot be negative.")
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return hours, minutes, secs


def make_duration(hours: int, minutes: int, seconds: int) -> int:
    """Validate form fields and return a positive duration in seconds."""
    if isinstance(hours, bool) or not isinstance(hours, int):
        raise ValueError("Hours must be a whole number.")
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise ValueError("Minutes must be a whole number.")
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        raise ValueError("Seconds must be a whole number.")
    if not 0 <= hours <= MAX_HOURS:
        raise ValueError(f"Hours must be between 0 and {MAX_HOURS}.")
    if not 0 <= minutes <= 59:
        raise ValueError("Minutes must be between 0 and 59.")
    if not 0 <= seconds <= 59:
        raise ValueError("Seconds must be between 0 and 59.")

    total = hours * 3600 + minutes * 60 + seconds
    if total <= 0:
        raise ValueError("Set a duration of at least one second.")
    return total


def clean_name(raw: str, *, fallback: str = "Timer") -> str:
    """Collapse whitespace, cap the length, and apply a fallback name."""
    name = " ".join((raw or "").split())
    name = name[:MAX_NAME_LENGTH].rstrip()
    return name or fallback


def format_clock(seconds: int, *, force_hours: bool = False) -> str:
    """Format a countdown clock: 05:00 below an hour, 1:05:00 from an hour."""
    hours, minutes, secs = split_duration(max(0, int(seconds)))
    if hours or force_hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_duration(seconds: int) -> str:
    """Format a duration for saved-timer rows, e.g. '1h 5m' or '45s'."""
    hours, minutes, secs = split_duration(max(0, int(seconds)))
    parts: list[str] = []
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def display_seconds(remaining: float) -> int:
    """Round a remaining-time float up so 05:00 is shown for the full first second."""
    return max(0, math.ceil(max(0.0, remaining)))


@dataclass(frozen=True)
class SavedTimer:
    """A timer preset persisted by the user."""

    id: str
    name: str
    seconds: int


class StoreError(Exception):
    """Raised when the saved-timer file cannot be read or written."""


class TimerStore:
    """JSON-backed saved timers with atomic writes.

    The in-memory list only changes after a successful disk write, so a
    failed save never leaves the UI showing data that was not persisted.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._timers: list[SavedTimer] = []

    @property
    def timers(self) -> tuple[SavedTimer, ...]:
        return tuple(self._timers)

    def load(self) -> None:
        """Load saved timers. A missing file simply means no saved timers."""
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._timers = []
            return
        except OSError as exc:
            raise StoreError(
                f"Couldn't read saved timers: {exc.strerror or exc}"
            ) from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StoreError("Saved timers file is not valid JSON.") from exc

        if not isinstance(data, dict) or not isinstance(data.get("timers"), list):
            raise StoreError("Saved timers file has an unexpected format.")

        timers: list[SavedTimer] = []
        seen_ids: set[str] = set()
        for item in data["timers"]:
            timer = self._parse_timer(item)
            if timer is None or timer.id in seen_ids:
                continue
            seen_ids.add(timer.id)
            timers.append(timer)
        self._timers = timers

    @staticmethod
    def _parse_timer(item: object) -> SavedTimer | None:
        if not isinstance(item, dict):
            return None
        timer_id = item.get("id")
        name = item.get("name")
        seconds = item.get("seconds")
        if not isinstance(timer_id, str) or not timer_id:
            return None
        if not isinstance(name, str):
            return None
        cleaned = clean_name(name, fallback="")
        if not cleaned:
            return None
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            return None
        if not 1 <= seconds <= MAX_SECONDS:
            return None
        return SavedTimer(id=timer_id, name=cleaned, seconds=seconds)

    def save(self, name: str, seconds: int) -> tuple[SavedTimer, bool]:
        """Create or update a timer, matched by name case-insensitively.

        Returns (saved_timer, was_updated). New timers are placed first.
        """
        name = clean_name(name)
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise ValueError("Duration must be a whole number of seconds.")
        if not 1 <= seconds <= MAX_SECONDS:
            raise ValueError("Duration is outside the supported range.")

        index = next(
            (
                i
                for i, timer in enumerate(self._timers)
                if timer.name.casefold() == name.casefold()
            ),
            None,
        )
        new_timers = list(self._timers)
        if index is None:
            timer = SavedTimer(id=uuid.uuid4().hex[:12], name=name, seconds=seconds)
            new_timers.insert(0, timer)
            updated = False
        else:
            timer = SavedTimer(
                id=self._timers[index].id, name=name, seconds=seconds
            )
            new_timers[index] = timer
            updated = True

        self._write(new_timers)
        self._timers = new_timers
        return timer, updated

    def delete(self, timer_id: str) -> bool:
        """Delete by id. Returns False when the id was not present."""
        new_timers = [timer for timer in self._timers if timer.id != timer_id]
        if len(new_timers) == len(self._timers):
            return False
        self._write(new_timers)
        self._timers = new_timers
        return True

    def _write(self, timers: list[SavedTimer]) -> None:
        payload = {
            "version": 1,
            "timers": [
                {"id": timer.id, "name": timer.name, "seconds": timer.seconds}
                for timer in timers
            ],
        }
        _write_json_atomic(self.path, payload, label="timers")


def _write_json_atomic(path: Path, payload: dict, *, label: str) -> None:
    """Write JSON through a temp file + rename, so a failure cannot truncate."""
    tmp_path: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix=".tmp-", suffix=".json", dir=str(path.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    except OSError as exc:
        raise StoreError(f"Couldn't save {label}: {exc.strerror or exc}") from exc
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def default_data_path(env: Mapping[str, str] | None = None) -> Path:
    """Return $XDG_DATA_HOME/simple-timer/timers.json (or ~/.local/share/...)."""
    env = os.environ if env is None else env
    xdg_data_home = env.get("XDG_DATA_HOME", "")
    if xdg_data_home and os.path.isabs(os.path.expanduser(xdg_data_home)):
        base = Path(os.path.expanduser(xdg_data_home))
    else:
        base = Path(env.get("HOME") or str(Path.home())) / ".local" / "share"
    return base / "simple-timer" / DATA_FILE_NAME


def default_settings_path(env: Mapping[str, str] | None = None) -> Path:
    """Return $XDG_CONFIG_HOME/simple-timer/settings.json."""
    env = os.environ if env is None else env
    xdg_config_home = env.get("XDG_CONFIG_HOME", "")
    if xdg_config_home and os.path.isabs(os.path.expanduser(xdg_config_home)):
        base = Path(os.path.expanduser(xdg_config_home))
    else:
        base = Path(env.get("HOME") or str(Path.home())) / ".config"
    return base / "simple-timer" / SETTINGS_FILE_NAME


class SettingsStore:
    """JSON-backed preferences. Only the overlay size is stored for now."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._overlay_size = DEFAULT_OVERLAY_SIZE

    @property
    def overlay_size(self) -> str:
        return self._overlay_size

    def load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._overlay_size = DEFAULT_OVERLAY_SIZE
            return
        except OSError as exc:
            raise StoreError(
                f"Couldn't read settings: {exc.strerror or exc}"
            ) from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StoreError("Settings file is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise StoreError("Settings file has an unexpected format.")

        size = data.get("overlay_size", DEFAULT_OVERLAY_SIZE)
        if size not in OVERLAY_SIZES:
            size = DEFAULT_OVERLAY_SIZE
        self._overlay_size = size

    def set_overlay_size(self, size: str) -> None:
        if size not in OVERLAY_SIZES:
            raise ValueError("Unknown overlay size.")
        self._write({"version": 1, "overlay_size": size})
        self._overlay_size = size

    def _write(self, payload: dict) -> None:
        _write_json_atomic(self.path, payload, label="settings")


class Countdown:
    """Monotonic-clock countdown state machine.

    States: ready -> running <-> paused, running -> finished.
    restart() returns to running with the full duration.
    """

    def __init__(
        self,
        name: str,
        seconds: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
            raise ValueError("Countdown duration must be a positive number of seconds.")
        self.name = clean_name(name)
        self.total = seconds
        self._clock = clock
        self._remaining = float(seconds)
        self._deadline: float | None = None
        self.state = "ready"

    def start(self) -> None:
        if self.state == "ready":
            self._deadline = self._clock() + self._remaining
            self.state = "running"

    def remaining(self, now: float | None = None) -> float:
        if self.state == "running":
            assert self._deadline is not None
            now = self._clock() if now is None else now
            return max(0.0, self._deadline - now)
        return self._remaining

    def fraction(self) -> float:
        """Elapsed fraction of the countdown, clamped to 0..1."""
        return min(1.0, max(0.0, 1.0 - self.remaining() / self.total))

    def poll(self) -> bool:
        """Transition to finished if the deadline passed. Returns True once."""
        if self.state != "running":
            return False
        assert self._deadline is not None
        if self._deadline - self._clock() > 0:
            return False
        self._remaining = 0.0
        self._deadline = None
        self.state = "finished"
        return True

    def pause(self) -> None:
        if self.state != "running":
            return
        assert self._deadline is not None
        self._remaining = max(0.0, self._deadline - self._clock())
        self._deadline = None
        if self._remaining <= 0:
            self._remaining = 0.0
            self.state = "finished"
        else:
            self.state = "paused"

    def resume(self) -> None:
        if self.state != "paused":
            return
        self._deadline = self._clock() + self._remaining
        self.state = "running"

    def restart(self) -> None:
        self._remaining = float(self.total)
        self._deadline = self._clock() + self._remaining
        self.state = "running"
