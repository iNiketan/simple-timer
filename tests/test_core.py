"""Tests for the GTK-free timer logic and storage."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from timer_core import (  # noqa: E402
    Countdown,
    DEFAULT_OVERLAY_SIZE,
    MAX_SECONDS,
    OVERLAY_SIZES,
    SavedTimer,
    SettingsStore,
    StoreError,
    TimerStore,
    clean_name,
    default_data_path,
    default_settings_path,
    display_seconds,
    format_clock,
    format_duration,
    make_duration,
    split_duration,
)


class FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FormattingTests(unittest.TestCase):
    def test_split_duration(self) -> None:
        self.assertEqual(split_duration(0), (0, 0, 0))
        self.assertEqual(split_duration(3661), (1, 1, 1))
        with self.assertRaises(ValueError):
            split_duration(-1)

    def test_make_duration(self) -> None:
        self.assertEqual(make_duration(0, 0, 1), 1)
        self.assertEqual(make_duration(1, 2, 3), 3723)
        self.assertEqual(make_duration(999, 59, 59), MAX_SECONDS)
        for args in (
            (0, 0, 0),
            (0, 60, 0),
            (0, 0, 60),
            (1000, 0, 0),
            (-1, 0, 0),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    make_duration(*args)

    def test_make_duration_rejects_non_integers(self) -> None:
        for args in ((True, 0, 0), (0, 1.5, 0), (0, 0, "1")):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    make_duration(*args)  # type: ignore[arg-type]

    def test_clean_name(self) -> None:
        self.assertEqual(clean_name("  Tea   break "), "Tea break")
        self.assertEqual(clean_name(""), "Timer")
        self.assertEqual(clean_name("   ", fallback="Focus"), "Focus")
        self.assertEqual(len(clean_name("x" * 100)), 40)

    def test_format_clock(self) -> None:
        self.assertEqual(format_clock(0), "00:00")
        self.assertEqual(format_clock(5), "00:05")
        self.assertEqual(format_clock(59), "00:59")
        self.assertEqual(format_clock(60), "01:00")
        self.assertEqual(format_clock(3599), "59:59")
        self.assertEqual(format_clock(3600), "1:00:00")
        self.assertEqual(format_clock(3600 + 61), "1:01:01")
        self.assertEqual(format_clock(3599, force_hours=True), "0:59:59")
        self.assertEqual(format_clock(MAX_SECONDS), "999:59:59")
        self.assertEqual(format_clock(-10), "00:00")

    def test_format_duration(self) -> None:
        self.assertEqual(format_duration(0), "0s")
        self.assertEqual(format_duration(45), "45s")
        self.assertEqual(format_duration(60), "1m")
        self.assertEqual(format_duration(90), "1m 30s")
        self.assertEqual(format_duration(3600), "1h")
        self.assertEqual(format_duration(3661), "1h 1m 1s")
        self.assertEqual(format_duration(3605), "1h 5s")

    def test_display_seconds_rounds_up(self) -> None:
        self.assertEqual(display_seconds(5.0), 5)
        self.assertEqual(display_seconds(4.99), 5)
        self.assertEqual(display_seconds(4.0), 4)
        self.assertEqual(display_seconds(0.0001), 1)
        self.assertEqual(display_seconds(0.0), 0)
        self.assertEqual(display_seconds(-2.0), 0)


class TimerStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "data" / "timers.json"
        self.store = TimerStore(self.path)

    def test_missing_file_means_empty(self) -> None:
        self.store.load()
        self.assertEqual(self.store.timers, ())

    def test_save_load_and_delete_round_trip(self) -> None:
        self.store.load()
        tea, updated = self.store.save("  Tea   break ", 300)
        self.assertFalse(updated)
        self.assertEqual(tea.name, "Tea break")
        self.assertEqual(tea.seconds, 300)
        self.assertTrue(self.path.exists())

        reloaded = TimerStore(self.path)
        reloaded.load()
        self.assertEqual(reloaded.timers, (tea,))

        self.assertTrue(reloaded.delete(tea.id))
        self.assertFalse(reloaded.delete(tea.id))
        self.assertEqual(reloaded.timers, ())
        on_disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["timers"], [])

    def test_upsert_matches_name_case_insensitively(self) -> None:
        self.store.load()
        first, updated = self.store.save("Tea", 180)
        self.assertFalse(updated)
        second, updated = self.store.save("tea", 240)
        self.assertTrue(updated)
        self.assertEqual(second.id, first.id)
        self.assertEqual(second.name, "tea")
        self.assertEqual(len(self.store.timers), 1)
        self.assertEqual(self.store.timers[0].seconds, 240)

    def test_newest_saved_timer_is_first(self) -> None:
        self.store.load()
        self.store.save("First", 60)
        self.store.save("Second", 120)
        self.assertEqual([t.name for t in self.store.timers], ["Second", "First"])

    def test_blank_name_becomes_timer_and_updates_previous(self) -> None:
        self.store.load()
        first, _ = self.store.save("   ", 30)
        self.assertEqual(first.name, "Timer")
        second, updated = self.store.save("", 45)
        self.assertTrue(updated)
        self.assertEqual(second.id, first.id)
        self.assertEqual(len(self.store.timers), 1)

    def test_corrupt_json_raises_and_keeps_file(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(StoreError):
            self.store.load()
        self.assertTrue(self.path.exists())
        self.assertEqual(self.store.timers, ())

    def test_unexpected_shape_raises(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"timers": "nope"}), encoding="utf-8")
        with self.assertRaises(StoreError):
            self.store.load()

    def test_invalid_entries_are_skipped(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "timers": [
                        {"id": "ok", "name": "Good", "seconds": 60},
                        {"id": "bad-seconds", "name": "Zero", "seconds": 0},
                        {"id": "bad-type", "name": "Bool", "seconds": True},
                        {"id": "", "name": "No id", "seconds": 10},
                        {"id": "blank-name", "name": "  ", "seconds": 10},
                        {"id": "ok", "name": "Duplicate", "seconds": 30},
                        "garbage",
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.store.load()
        self.assertEqual(
            self.store.timers,
            (SavedTimer(id="ok", name="Good", seconds=60),),
        )

    def test_failed_read_and_write_raise_store_error(self) -> None:
        self.store.load()
        self.store.save("Kept", 60)
        blocker = Path(self.temp.name) / "not-a-directory"
        blocker.write_text("", encoding="utf-8")
        failing = TimerStore(blocker / "timers.json")
        with self.assertRaises(StoreError):
            failing.load()
        self.assertEqual(failing.timers, ())

        broken = TimerStore(self.path)
        broken.load()
        broken.path = blocker / "timers.json"  # parent is a file
        with self.assertRaises(StoreError):
            broken.save("Never saved", 10)
        self.assertEqual([t.name for t in broken.timers], ["Kept"])

    def test_no_temp_files_left_after_write(self) -> None:
        self.store.load()
        self.store.save("Tea", 60)
        self.store.save("Coffee", 90)
        names = sorted(p.name for p in self.path.parent.iterdir())
        self.assertEqual(names, ["timers.json"])

    def test_save_rejects_invalid_duration(self) -> None:
        self.store.load()
        for seconds in (0, -5, MAX_SECONDS + 1, True, 1.5):
            with self.subTest(seconds=seconds):
                with self.assertRaises(ValueError):
                    self.store.save("Bad", seconds)  # type: ignore[arg-type]

    def test_default_data_path_respects_xdg_data_home(self) -> None:
        path = default_data_path({"XDG_DATA_HOME": "/tmp/custom-data", "HOME": "/home/x"})
        self.assertEqual(path, Path("/tmp/custom-data/simple-timer/timers.json"))

    def test_default_data_path_falls_back_to_home(self) -> None:
        path = default_data_path({"HOME": "/home/x"})
        self.assertEqual(path, Path("/home/x/.local/share/simple-timer/timers.json"))
        relative = default_data_path({"XDG_DATA_HOME": "relative", "HOME": "/home/x"})
        self.assertEqual(relative, Path("/home/x/.local/share/simple-timer/timers.json"))


class SettingsStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "config" / "settings.json"
        self.settings = SettingsStore(self.path)

    def test_missing_file_uses_default_size(self) -> None:
        self.settings.load()
        self.assertEqual(self.settings.overlay_size, DEFAULT_OVERLAY_SIZE)
        self.assertEqual(DEFAULT_OVERLAY_SIZE, "medium")

    def test_size_persists_across_loads(self) -> None:
        self.settings.load()
        self.assertEqual(set(OVERLAY_SIZES), {"compact", "medium", "large"})
        self.settings.set_overlay_size("compact")
        self.assertEqual(self.settings.overlay_size, "compact")
        self.assertTrue(self.settings.path.exists())

        reloaded = SettingsStore(self.path)
        reloaded.load()
        self.assertEqual(reloaded.overlay_size, "compact")

        reloaded.set_overlay_size("large")
        again = SettingsStore(self.path)
        again.load()
        self.assertEqual(again.overlay_size, "large")
        on_disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["overlay_size"], "large")

    def test_unknown_stored_size_falls_back_to_default(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"version": 1, "overlay_size": "huge"}), encoding="utf-8"
        )
        self.settings.load()
        self.assertEqual(self.settings.overlay_size, DEFAULT_OVERLAY_SIZE)

    def test_missing_key_uses_default(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"version": 1}), encoding="utf-8")
        self.settings.load()
        self.assertEqual(self.settings.overlay_size, DEFAULT_OVERLAY_SIZE)

    def test_corrupt_or_invalid_settings_raise_store_error(self) -> None:
        self.path.parent.mkdir(parents=True)
        for content in ("{bad json", "[]"):
            self.path.write_text(content, encoding="utf-8")
            with self.subTest(content=content):
                with self.assertRaises(StoreError):
                    self.settings.load()

    def test_invalid_size_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.settings.set_overlay_size("tiny")
        self.assertEqual(self.settings.overlay_size, DEFAULT_OVERLAY_SIZE)
        self.assertFalse(self.path.exists())

    def test_failed_write_does_not_mutate_memory(self) -> None:
        self.settings.load()
        self.settings.set_overlay_size("compact")
        blocker = Path(self.temp.name) / "blocker"
        blocker.write_text("", encoding="utf-8")
        broken = SettingsStore(blocker / "settings.json")
        with self.assertRaises(StoreError):
            broken.set_overlay_size("large")
        self.assertEqual(broken.overlay_size, DEFAULT_OVERLAY_SIZE)

        self.settings.path = blocker / "settings.json"
        with self.assertRaises(StoreError):
            self.settings.set_overlay_size("large")
        self.assertEqual(self.settings.overlay_size, "compact")
        self.assertEqual(
            [p.name for p in self.path.parent.iterdir()], ["settings.json"]
        )

    def test_default_settings_path_respects_xdg_config_home(self) -> None:
        path = default_settings_path(
            {"XDG_CONFIG_HOME": "/tmp/custom-config", "HOME": "/home/x"}
        )
        self.assertEqual(path, Path("/tmp/custom-config/simple-timer/settings.json"))

    def test_default_settings_path_falls_back_to_home(self) -> None:
        path = default_settings_path({"HOME": "/home/x"})
        self.assertEqual(path, Path("/home/x/.config/simple-timer/settings.json"))
        relative = default_settings_path(
            {"XDG_CONFIG_HOME": "relative", "HOME": "/home/x"}
        )
        self.assertEqual(relative, Path("/home/x/.config/simple-timer/settings.json"))


class CountdownTests(unittest.TestCase):
    def make(self, seconds: int = 10) -> tuple[Countdown, FakeClock]:
        clock = FakeClock()
        return Countdown("Tea", seconds, clock=clock), clock

    def test_rejects_bad_duration(self) -> None:
        for seconds in (0, -1, True):
            with self.subTest(seconds=seconds):
                with self.assertRaises(ValueError):
                    Countdown("x", seconds)  # type: ignore[arg-type]

    def test_lifecycle_and_accuracy(self) -> None:
        countdown, clock = self.make(10)
        self.assertEqual(countdown.state, "ready")
        self.assertEqual(countdown.remaining(), 10.0)
        self.assertEqual(countdown.fraction(), 0.0)

        countdown.start()
        self.assertEqual(countdown.state, "running")
        clock.advance(2.5)
        self.assertAlmostEqual(countdown.remaining(), 7.5)
        self.assertFalse(countdown.poll())
        self.assertAlmostEqual(countdown.fraction(), 0.25)

        countdown.pause()
        self.assertEqual(countdown.state, "paused")
        clock.advance(100)
        self.assertAlmostEqual(countdown.remaining(), 7.5)
        self.assertFalse(countdown.poll())

        countdown.resume()
        self.assertEqual(countdown.state, "running")
        clock.advance(7.5)
        self.assertTrue(countdown.poll())
        self.assertEqual(countdown.state, "finished")
        self.assertEqual(countdown.remaining(), 0.0)
        self.assertEqual(countdown.fraction(), 1.0)
        self.assertFalse(countdown.poll())
        self.assertEqual(display_seconds(countdown.remaining()), 0)

    def test_pause_is_ignored_unless_running(self) -> None:
        countdown, clock = self.make(5)
        countdown.pause()
        self.assertEqual(countdown.state, "ready")
        countdown.resume()
        self.assertEqual(countdown.state, "ready")
        countdown.start()
        clock.advance(10)
        self.assertEqual(countdown.state, "running")  # poll() is the transition point
        self.assertTrue(countdown.poll())
        countdown.restart()
        self.assertEqual(countdown.state, "running")
        self.assertEqual(countdown.remaining(), 5.0)
        self.assertFalse(countdown.poll())

    def test_pause_at_deadline_finishes(self) -> None:
        countdown, clock = self.make(5)
        countdown.start()
        clock.advance(5)
        countdown.pause()
        self.assertEqual(countdown.state, "finished")
        self.assertEqual(countdown.remaining(), 0.0)

    def test_restart_from_paused_and_finished(self) -> None:
        countdown, clock = self.make(20)
        countdown.start()
        clock.advance(8)
        countdown.pause()
        countdown.restart()
        self.assertEqual(countdown.state, "running")
        self.assertEqual(countdown.remaining(), 20.0)
        clock.advance(25)
        self.assertTrue(countdown.poll())
        countdown.restart()
        self.assertEqual(countdown.state, "running")
        self.assertEqual(countdown.remaining(), 20.0)
        self.assertAlmostEqual(countdown.fraction(), 0.0)

    def test_start_is_idempotent_after_running(self) -> None:
        countdown, clock = self.make(10)
        countdown.start()
        clock.advance(3)
        countdown.start()
        self.assertAlmostEqual(countdown.remaining(), 7.0)

    def test_remaining_clamps_at_zero_before_poll(self) -> None:
        countdown, clock = self.make(3)
        countdown.start()
        clock.advance(50)
        self.assertEqual(countdown.remaining(), 0.0)
        self.assertEqual(countdown.fraction(), 1.0)
        self.assertTrue(countdown.poll())


if __name__ == "__main__":
    unittest.main(verbosity=2)
