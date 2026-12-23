#!/usr/bin/python3
"""Simple Timer: a tiny GTK3 countdown timer with a floating overlay.

Run this file directly with the system Python (it needs PyGObject/GTK 3):

    ./simple-timer
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_ID = os.environ.get("SIMPLE_TIMER_APP_ID") or "io.github.simpletimer.Timer"
TICK_MS = 200
FINISH_NOTIFICATION_ID = "timer-finished"

# Overlay presets: window width, card spacing, name width and icon/button gaps.
OVERLAY_SPECS = {
    "compact": {
        "width": 256,
        "spacing": 7,
        "name_chars": 15,
        "icon": 12,
        "top_gap": 1,
        "action_gap": 6,
    },
    "medium": {
        "width": 332,
        "spacing": 10,
        "name_chars": 22,
        "icon": 14,
        "top_gap": 4,
        "action_gap": 8,
    },
    "large": {
        "width": 404,
        "spacing": 12,
        "name_chars": 28,
        "icon": 16,
        "top_gap": 4,
        "action_gap": 10,
    },
}
SIZE_LABELS = {"compact": "Compact", "medium": "Medium", "large": "Large"}


def _prefer_x11_for_overlay() -> None:
    """Re-exec under X11/XWayland so the overlay can stay above all windows.

    GNOME's native Wayland backend does not let an ordinary client set
    "always on top". XWayland does honor the EWMH state, so when an X
    display is available we restart once with GDK_BACKEND=x11.
    """
    if os.environ.get("SIMPLE_TIMER_NATIVE") == "1":
        return
    if os.environ.get("GDK_BACKEND") == "x11":
        return
    if not os.environ.get("DISPLAY"):
        return
    env = os.environ.copy()
    env["GDK_BACKEND"] = "x11"
    try:
        os.execvpe(
            sys.executable,
            [sys.executable, os.path.abspath(__file__), *sys.argv[1:]],
            env,
        )
    except OSError:
        pass


if __name__ == "__main__":
    _prefer_x11_for_overlay()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from timer_core import (  # noqa: E402
    DEFAULT_OVERLAY_SIZE,
    OVERLAY_SIZES,
    Countdown,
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
)


def _icon_path() -> Path:
    return Path(__file__).with_name("simple-timer.svg")


def _make_translucent(window: Gtk.Window) -> None:
    """Give a toplevel an RGBA surface so rounded corners are transparent."""
    screen = window.get_screen()
    if screen is not None and screen.is_composited():
        visual = screen.get_rgba_visual()
        if visual is not None:
            window.set_visual(visual)
            window.set_app_paintable(True)


def _install_styles() -> None:
    css_path = Path(__file__).with_name("style.css")
    try:
        css = css_path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - only on a broken install
        print(f"Timer: could not read {css_path.name}: {exc}", file=sys.stderr)
        return
    provider = Gtk.CssProvider()
    try:
        # Newer PyGObject accepts str; older releases want UTF-8 bytes.
        try:
            provider.load_from_data(css)
        except (TypeError, AttributeError):
            provider.load_from_data(css.encode("utf-8"))
    except GLib.Error as exc:  # pragma: no cover - only on a broken GTK install
        print(f"Timer: could not load styles: {exc}", file=sys.stderr)
    screen = Gdk.Screen.get_default()
    if screen is not None:
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )


class TimerOverlay:
    """Small always-on-top window showing the active countdown."""

    def __init__(
        self, app: "SimpleTimerApp", countdown: Countdown, size: str = "medium"
    ) -> None:
        self.app = app
        self.countdown = countdown
        self.size = size if size in OVERLAY_SPECS else "medium"
        self._closed = False
        self._tick_id = 0
        self._ring_id = 0
        self._fit_id = 0
        self._fit_attempts = 5
        self._beeps_left = 0
        self._last_clock: str | None = None
        self._last_state: str | None = None
        self._last_pos: tuple[int, int] | None = None

        self.window = self._build_window()
        self._apply_size(self.size, resize=False)
        self._apply_state("running")
        self._refresh()

    # -- construction -------------------------------------------------
    def _build_window(self) -> Gtk.Window:
        window = Gtk.Window(title="Timer overlay")
        self.app.add_window(window)
        window.set_decorated(False)
        window.set_resizable(True)
        window.set_skip_taskbar_hint(True)
        window.set_skip_pager_hint(True)
        window.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        window.set_accept_focus(False)
        window.set_focus_on_map(False)
        window.set_keep_above(True)
        window.stick()
        window.get_style_context().add_class("overlay-window")
        window.connect("delete-event", self._on_delete)
        window.connect("destroy", self._on_destroy)
        window.connect("size-allocate", self._on_size_allocate)
        _make_translucent(window)

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.root.get_style_context().add_class("overlay-root")
        window.add(self.root)

        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.card.get_style_context().add_class("overlay-card")
        self.root.pack_start(self.card, True, True, 0)

        self.top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.card.pack_start(self.top, False, False, 0)
        top = self.top

        # Clicking the name/time area brings the main window back.
        self.open_button = Gtk.Button()
        self.open_button.set_relief(Gtk.ReliefStyle.NONE)
        self.open_button.set_can_focus(False)
        self.open_button.set_hexpand(True)
        self.open_button.set_tooltip_text("Open Timer")
        self.open_button.get_accessible().set_name("Open Timer")
        self.open_button.get_style_context().add_class("overlay-clickable")
        self.open_button.connect("clicked", self._on_open_clicked)
        top.pack_start(self.open_button, True, True, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.open_button.add(body)

        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        dot = Gtk.Label(label="●")
        dot.get_style_context().add_class("overlay-dot")
        dot.set_valign(Gtk.Align.CENTER)
        name_row.pack_start(dot, False, False, 0)

        self.title_label = Gtk.Label(label=self.countdown.name)
        self.title_label.set_xalign(0.0)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_max_width_chars(22)
        self.title_label.get_style_context().add_class("overlay-name")
        name_row.pack_start(self.title_label, True, True, 0)
        body.pack_start(name_row, False, False, 0)

        self.time_label = Gtk.Label(label="00:00")
        self.time_label.set_xalign(0.0)
        self.time_label.get_style_context().add_class("overlay-time")
        body.pack_start(self.time_label, False, False, 0)

        # One button shrinks to compact and restores the previous size.
        self.size_image = Gtk.Image.new_from_icon_name(
            "zoom-out-symbolic", Gtk.IconSize.MENU
        )
        self.size_image.set_pixel_size(14)
        self.size_button = Gtk.Button()
        self.size_button.get_style_context().add_class("overlay-icon-button")
        self.size_button.get_style_context().add_class("overlay-size-button")
        self.size_button.set_relief(Gtk.ReliefStyle.NONE)
        self.size_button.set_valign(Gtk.Align.START)
        self.size_button.set_halign(Gtk.Align.END)
        self.size_button.set_can_focus(False)
        self.size_button.set_tooltip_text("Shrink overlay")
        self.size_button.get_accessible().set_name("Shrink overlay")
        self.size_button.add(self.size_image)
        self.size_button.connect(
            "clicked", lambda _button: self.app.toggle_overlay_compact()
        )
        top.pack_start(self.size_button, False, False, 0)

        self.close_image = Gtk.Image.new_from_icon_name(
            "window-close-symbolic", Gtk.IconSize.MENU
        )
        self.close_image.set_pixel_size(14)
        close_button = Gtk.Button()
        close_button.get_style_context().add_class("overlay-icon-button")
        close_button.get_style_context().add_class("overlay-close")
        close_button.set_relief(Gtk.ReliefStyle.NONE)
        close_button.set_valign(Gtk.Align.START)
        close_button.set_halign(Gtk.Align.END)
        close_button.set_can_focus(False)
        close_button.set_tooltip_text("Stop timer")
        close_button.get_accessible().set_name("Stop timer")
        close_button.add(self.close_image)
        close_button.connect("clicked", lambda _button: self.app.dismiss_overlay())
        top.pack_start(close_button, False, False, 0)

        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(False)
        self.progress.set_fraction(0.0)
        self.progress.get_style_context().add_class("overlay-progress")
        self.card.pack_start(self.progress, False, False, 0)

        self.actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.actions.set_homogeneous(True)
        actions = self.actions
        self.primary_button = Gtk.Button(label="Pause")
        self.primary_button.get_style_context().add_class("overlay-action")
        self.primary_button.get_style_context().add_class("primary")
        self.primary_button.set_can_focus(False)
        self.primary_button.connect("clicked", self._on_primary_clicked)
        self.secondary_button = Gtk.Button(label="Restart")
        self.secondary_button.get_style_context().add_class("overlay-action")
        self.secondary_button.set_can_focus(False)
        self.secondary_button.connect("clicked", self._on_secondary_clicked)
        actions.pack_start(self.primary_button, True, True, 0)
        actions.pack_start(self.secondary_button, True, True, 0)
        self.card.pack_start(actions, False, False, 0)

        return window

    # -- size presets -------------------------------------------------
    def set_size(self, size: str) -> None:
        if size not in OVERLAY_SPECS or size == self.size:
            return
        self._apply_size(size)

    def _apply_size(self, size: str, *, resize: bool = True) -> None:
        spec = OVERLAY_SPECS[size]
        self.size = size
        for widget in (self.window, self.root, self.card):
            context = widget.get_style_context()
            for candidate in OVERLAY_SIZES:
                css_class = f"size-{candidate}"
                if context.has_class(css_class):
                    context.remove_class(css_class)
            context.add_class(f"size-{size}")

        self.window.set_size_request(spec["width"], -1)
        self.root.set_size_request(spec["width"], -1)
        self.card.set_spacing(spec["spacing"])
        self.top.set_spacing(spec["top_gap"])
        self.actions.set_spacing(spec["action_gap"])
        self.title_label.set_max_width_chars(spec["name_chars"])

        compact = size == "compact"
        self.size_image.set_from_icon_name(
            "zoom-in-symbolic" if compact else "zoom-out-symbolic",
            Gtk.IconSize.MENU,
        )
        self.size_image.set_pixel_size(spec["icon"])
        self.close_image.set_pixel_size(spec["icon"])
        tip = "Expand overlay" if compact else "Shrink overlay"
        self.size_button.set_tooltip_text(tip)
        self.size_button.get_accessible().set_name(tip)

        if self._last_state is not None:
            # The finished-state title depends on how much room there is.
            self._last_state = None
            self._refresh()
        self.window.queue_resize()
        if resize:
            self._fit_attempts = 5
            self._schedule_fit()

    def _schedule_fit(self, delay_ms: int = 30) -> None:
        """Refit once GTK has recomputed the new size's CSS metrics."""
        if self._closed:
            return
        if self._fit_id:
            GLib.source_remove(self._fit_id)
        self._fit_id = GLib.timeout_add(delay_ms, self._fit_window)

    def _fit_window(self) -> bool:
        self._fit_id = 0
        if self._closed or not self.window.get_visible():
            return False
        width = OVERLAY_SPECS[self.size]["width"]
        self.root.queue_resize()
        _minimum, natural_height = self.root.get_preferred_height_for_width(width)
        allocation = self.window.get_allocation()
        if allocation.width != width or allocation.height != natural_height:
            self.window.resize(width, max(1, natural_height))
        # CSS metrics can settle over a couple of frames, so repeat a few
        # times even if this pass looked stable; the last pass wins.
        if self._fit_attempts > 0:
            self._fit_attempts -= 1
            self._schedule_fit(35)
        return False

    # -- lifecycle ----------------------------------------------------
    def start(self) -> None:
        self.window.show_all()
        self.countdown.start()
        self._refresh()
        self._schedule_tick()
        self._fit_attempts = 5
        self._schedule_fit()

    def close(self) -> None:
        """Stop timers and destroy the overlay window."""
        if self._closed:
            return
        self._closed = True
        self._cleanup()
        self.window.destroy()

    def _cleanup(self) -> None:
        self._stop_tick()
        self._stop_ring()
        if self._fit_id:
            GLib.source_remove(self._fit_id)
            self._fit_id = 0
        self._withdraw_notification()

    def _on_destroy(self, _widget: Gtk.Widget) -> None:
        self._closed = True
        self._cleanup()

    def _on_delete(self, *_args: object) -> bool:
        self.app.dismiss_overlay()
        return True

    # -- positioning --------------------------------------------------
    def _on_size_allocate(
        self, _widget: Gtk.Widget, allocation: Gdk.Rectangle
    ) -> None:
        if allocation.width <= 1 or self._closed:
            return
        position = self._target_position(allocation.width)
        if position is not None and position != self._last_pos:
            self._last_pos = position
            self.window.move(*position)

    def _target_position(self, width: int) -> tuple[int, int] | None:
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() if display is not None else None
        margin = 8  # plus 10px transparent padding = 18px visual margin
        if monitor is not None:
            area = monitor.get_workarea()
            return (area.x + area.width - width - margin, area.y + margin)
        screen = self.window.get_screen()
        if screen is None:
            return None
        monitor_index = screen.get_primary_monitor()
        area = screen.get_monitor_workarea(
            monitor_index if monitor_index >= 0 else 0
        )
        return (area.x + area.width - width - margin, area.y + margin)

    # -- rendering ----------------------------------------------------
    def _apply_state(self, state: str) -> None:
        context = self.card.get_style_context()
        for css_class in ("paused", "done"):
            if context.has_class(css_class):
                context.remove_class(css_class)

        if state == "finished":
            context.add_class("done")
            self.primary_button.set_label("Restart")
            self.secondary_button.set_label("Dismiss")
            if self.countdown.name == "Timer" or self.size == "compact":
                self.title_label.set_text("Time's up")
            else:
                self.title_label.set_text(f"Time's up · {self.countdown.name}")
        elif state == "paused":
            context.add_class("paused")
            self.primary_button.set_label("Resume")
            self.secondary_button.set_label("Restart")
            self.title_label.set_text(self.countdown.name)
        else:
            self.primary_button.set_label("Pause")
            self.secondary_button.set_label("Restart")
            self.title_label.set_text(self.countdown.name)

    def _refresh(self) -> None:
        state = self.countdown.state
        if state != self._last_state:
            self._apply_state(state)
            self._last_state = state

        clock = format_clock(
            display_seconds(self.countdown.remaining()),
            force_hours=self.countdown.total >= 3600,
        )
        if clock != self._last_clock:
            self.time_label.set_text(clock)
            self._last_clock = clock
        self.progress.set_fraction(self.countdown.fraction())

    def _schedule_tick(self) -> None:
        if (
            self._tick_id == 0
            and not self._closed
            and self.countdown.state == "running"
        ):
            self._tick_id = GLib.timeout_add(TICK_MS, self._on_tick)

    def _stop_tick(self) -> None:
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0

    def _on_tick(self) -> bool:
        if self._closed:
            self._tick_id = 0
            return False
        if self.countdown.poll():
            self._tick_id = 0
            self._refresh()
            self._ring()
            self._notify_done()
            return False
        self._refresh()
        return True

    # -- actions ------------------------------------------------------
    def _on_primary_clicked(self, _button: Gtk.Button) -> None:
        state = self.countdown.state
        if state == "running":
            self._stop_tick()
            self.countdown.pause()
            self._refresh()
            if self.countdown.state == "finished":
                self._ring()
                self._notify_done()
        elif state == "paused":
            self.countdown.resume()
            self._refresh()
            self._schedule_tick()
        elif state == "finished":
            self._restart()

    def _on_secondary_clicked(self, _button: Gtk.Button) -> None:
        if self.countdown.state == "finished":
            self.app.dismiss_overlay()
        else:
            self._restart()

    def _restart(self) -> None:
        self._stop_tick()
        self._stop_ring()
        self._withdraw_notification()
        self.countdown.restart()
        self._refresh()
        self._schedule_tick()

    def _on_open_clicked(self, _button: Gtk.Button) -> None:
        self.app.show_main()

    # -- completion feedback -----------------------------------------
    def _ring(self) -> None:
        self._stop_ring()
        try:
            Gdk.beep()
        except Exception:  # pragma: no cover - a missing bell must not break the timer
            pass
        self._beeps_left = 2
        self._ring_id = GLib.timeout_add(450, self._ring_tick)

    def _ring_tick(self) -> bool:
        if self._closed:
            self._ring_id = 0
            return False
        try:
            Gdk.beep()
        except Exception:
            pass
        self._beeps_left -= 1
        if self._beeps_left <= 0:
            self._ring_id = 0
            return False
        return True

    def _stop_ring(self) -> None:
        if self._ring_id:
            GLib.source_remove(self._ring_id)
            self._ring_id = 0
        self._beeps_left = 0

    def _notify_done(self) -> None:
        notification = Gio.Notification.new("Time's up")
        if self.countdown.name == "Timer":
            notification.set_body("Your timer has finished.")
        else:
            notification.set_body(f"{self.countdown.name} has finished.")
        notification.set_priority(Gio.NotificationPriority.HIGH)
        self.app.send_notification(FINISH_NOTIFICATION_ID, notification)

    def _withdraw_notification(self) -> None:
        if self.app is not None:
            self.app.withdraw_notification(FINISH_NOTIFICATION_ID)


class SimpleTimerApp(Gtk.Application):
    """Owns the main window, the saved-timer list, and at most one overlay."""

    def __init__(self, store: TimerStore, settings: SettingsStore) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.store = store
        self.settings = settings
        self.window: Gtk.Window | None = None
        self.overlay: TimerOverlay | None = None
        self.overlay_size = settings.overlay_size
        self._expanded_overlay_size = (
            "medium" if self.overlay_size == "compact" else self.overlay_size
        )
        self._startup_error: str | None = None
        self._status_timeout = 0
        self._shutting_down = False

        # Widgets that only exist while the main window exists.
        self.name_entry: Gtk.Entry | None = None
        self.hours_spin: Gtk.SpinButton | None = None
        self.minutes_spin: Gtk.SpinButton | None = None
        self.seconds_spin: Gtk.SpinButton | None = None
        self.status_label: Gtk.Label | None = None
        self.saved_list: Gtk.ListBox | None = None
        self.saved_count: Gtk.Label | None = None
        self.saved_stack: Gtk.Stack | None = None
        self._size_buttons: dict[str, Gtk.Button] = {}

    # -- GApplication ------------------------------------------------
    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.set_property("gtk-application-prefer-dark-theme", True)
        _install_styles()

        icon = _icon_path()
        if icon.exists():
            try:
                Gtk.Window.set_default_icon_from_file(str(icon))
            except GLib.Error:
                pass

        errors: list[str] = []
        try:
            self.store.load()
        except StoreError as exc:
            errors.append(str(exc))
        try:
            self.settings.load()
        except StoreError as exc:
            errors.append(str(exc))
        self._startup_error = " ".join(errors) or None
        self.overlay_size = self.settings.overlay_size
        self._expanded_overlay_size = (
            "medium" if self.overlay_size == "compact" else self.overlay_size
        )

    def do_activate(self) -> None:
        self.show_main()

    def do_shutdown(self) -> None:
        self._shutting_down = True
        self._clear_status_timeout()
        if self.overlay is not None:
            overlay = self.overlay
            self.overlay = None
            overlay.close()
        Gtk.Application.do_shutdown(self)

    # -- main window -------------------------------------------------
    def show_main(self) -> None:
        if self._shutting_down:
            return
        if self.window is None:
            self._build_main_window()
            assert self.window is not None
            self.window.show_all()
            # Refresh after show_all(): Gtk.Stack's visible child must be
            # re-selected after a recursive show, otherwise startup data
            # is hidden behind the empty-state page.
            self._refresh_saved_timers()
            self._sync_size_controls()
            if self._startup_error:
                self._show_status(self._startup_error, "error")
            if self.name_entry is not None:
                self.name_entry.grab_focus()
        else:
            self.window.show()
        timestamp = Gtk.get_current_event_time()
        if timestamp:
            self.window.present_with_time(timestamp)
        else:
            self.window.present()

    def _build_main_window(self) -> None:
        window = Gtk.Window(title="Timer")
        self.add_window(window)
        window.get_style_context().add_class("main-window")
        window.set_decorated(False)
        window.set_default_size(464, 710)
        window.set_size_request(420, 560)
        window.set_position(Gtk.WindowPosition.CENTER)
        window.connect("delete-event", self._on_main_delete)
        window.connect("destroy", self._on_main_destroy)
        _make_translucent(window)

        # Outer transparent padding holds the shadow; the shell inside it
        # draws the rounded shape on all four corners.
        pad = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pad.get_style_context().add_class("window-pad")
        window.add(pad)

        shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        shell.get_style_context().add_class("main-shell")
        pad.pack_start(shell, True, True, 0)
        shell.pack_start(self._build_titlebar(window), False, False, 0)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.set_margin_start(18)
        root.set_margin_end(18)
        root.set_margin_top(14)
        root.set_margin_bottom(16)
        shell.pack_start(root, True, True, 0)

        root.pack_start(self._build_form_card(), False, False, 0)
        root.pack_start(self._build_saved_section(), True, True, 0)
        self.window = window

    def _build_titlebar(self, window: Gtk.Window) -> Gtk.Widget:
        bar = Gtk.EventBox()
        bar.get_style_context().add_class("app-titlebar")
        bar.connect("button-press-event", self._on_titlebar_pressed)

        overlay = Gtk.Overlay()
        overlay.set_margin_top(8)
        overlay.set_margin_bottom(6)
        overlay.set_margin_start(10)
        overlay.set_margin_end(8)

        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        titles.set_halign(Gtk.Align.CENTER)
        titles.set_valign(Gtk.Align.CENTER)
        title = Gtk.Label(label="Timer")
        title.get_style_context().add_class("app-title")
        subtitle = Gtk.Label(label="Floating countdown")
        subtitle.get_style_context().add_class("app-subtitle")
        titles.pack_start(title, False, False, 0)
        titles.pack_start(subtitle, False, False, 0)
        overlay.add(titles)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        controls.set_halign(Gtk.Align.END)
        controls.set_valign(Gtk.Align.CENTER)

        minimize_button = Gtk.Button()
        minimize_button.get_style_context().add_class("title-button")
        minimize_button.set_relief(Gtk.ReliefStyle.NONE)
        minimize_button.set_tooltip_text("Minimize")
        minimize_button.get_accessible().set_name("Minimize")
        minimize_icon = Gtk.Image.new_from_icon_name(
            "window-minimize-symbolic", Gtk.IconSize.MENU
        )
        minimize_icon.set_pixel_size(14)
        minimize_button.add(minimize_icon)
        minimize_button.connect("clicked", lambda _button: window.iconify())
        controls.pack_start(minimize_button, False, False, 0)

        close_button = Gtk.Button()
        close_button.get_style_context().add_class("title-button")
        close_button.get_style_context().add_class("close-button")
        close_button.set_relief(Gtk.ReliefStyle.NONE)
        close_button.set_tooltip_text("Close")
        close_button.get_accessible().set_name("Close")
        close_icon = Gtk.Image.new_from_icon_name(
            "window-close-symbolic", Gtk.IconSize.MENU
        )
        close_icon.set_pixel_size(14)
        close_button.add(close_icon)
        close_button.connect("clicked", lambda _button: window.close())
        controls.pack_start(close_button, False, False, 0)

        overlay.add_overlay(controls)
        bar.add(overlay)
        return bar

    def _on_titlebar_pressed(
        self, _widget: Gtk.Widget, event: Gdk.EventButton
    ) -> bool:
        if event.type == Gdk.EventType.BUTTON_PRESS and event.button == 1:
            if self.window is not None:
                self.window.begin_move_drag(
                    event.button, int(event.x_root), int(event.y_root), event.time
                )
            return True
        return False

    def _build_form_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=11)
        card.get_style_context().add_class("card")
        card.get_style_context().add_class("form-card")

        title = Gtk.Label(label="New timer")
        title.set_xalign(0.0)
        title.get_style_context().add_class("section-title")
        card.pack_start(title, False, False, 0)

        name_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        name_label = Gtk.Label(label="Timer name")
        name_label.set_xalign(0.0)
        name_label.get_style_context().add_class("field-label")
        name_group.pack_start(name_label, False, False, 0)

        self.name_entry = Gtk.Entry()
        self.name_entry.set_placeholder_text("e.g. Tea, Workout, Focus")
        self.name_entry.set_max_length(40)
        self.name_entry.get_style_context().add_class("timer-entry")
        self.name_entry.get_accessible().set_name("Timer name")
        self.name_entry.connect("activate", self._on_start_clicked)
        name_group.pack_start(self.name_entry, False, False, 0)
        card.pack_start(name_group, False, False, 0)

        duration_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        duration_row.set_homogeneous(True)
        self.hours_spin = self._make_spin(0, 999, 0, "Hours")
        self.minutes_spin = self._make_spin(0, 59, 5, "Minutes")
        self.seconds_spin = self._make_spin(0, 59, 0, "Seconds")
        for spin, label_text in (
            (self.hours_spin, "Hours"),
            (self.minutes_spin, "Minutes"),
            (self.seconds_spin, "Seconds"),
        ):
            group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            label = Gtk.Label(label=label_text)
            label.set_xalign(0.0)
            label.get_style_context().add_class("field-label")
            group.pack_start(label, False, False, 0)
            group.pack_start(spin, False, False, 0)
            duration_row.pack_start(group, True, True, 0)
        card.pack_start(duration_row, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        start_button = Gtk.Button(label="Start timer")
        start_button.get_style_context().add_class("primary-btn")
        start_button.set_hexpand(True)
        start_button.connect("clicked", self._on_start_clicked)
        save_button = Gtk.Button(label="Save")
        save_button.get_style_context().add_class("secondary-btn")
        save_button.set_tooltip_text("Save this timer for later")
        save_button.connect("clicked", self._on_save_clicked)
        actions.pack_start(start_button, True, True, 0)
        actions.pack_start(save_button, False, False, 0)
        card.pack_start(actions, False, False, 0)

        self.status_label = Gtk.Label(label="")
        self.status_label.set_xalign(0.0)
        self.status_label.set_line_wrap(True)
        self.status_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.status_label.set_max_width_chars(48)
        self.status_label.get_style_context().add_class("form-status")
        self.status_label.set_no_show_all(True)
        self.status_label.hide()
        card.pack_start(self.status_label, False, False, 0)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        size_label = Gtk.Label(label="Overlay size")
        size_label.set_xalign(0.0)
        size_label.set_hexpand(True)
        size_label.set_tooltip_text("Choose how large the floating timer panel is")
        size_label.get_style_context().add_class("field-label")
        footer.pack_start(size_label, True, True, 0)

        size_switch = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        size_switch.get_style_context().add_class("size-switch")
        size_switch.set_valign(Gtk.Align.CENTER)
        self._size_buttons = {}
        for size in OVERLAY_SIZES:
            label = SIZE_LABELS[size]
            button = Gtk.Button(label=label)
            button.get_style_context().add_class("size-pill")
            button.set_tooltip_text(f"Use a {label.lower()} floating timer panel")
            button.connect("clicked", self._on_overlay_size_clicked, size)
            size_switch.pack_start(button, False, False, 0)
            self._size_buttons[size] = button
        footer.pack_end(size_switch, False, False, 0)
        card.pack_start(footer, False, False, 0)
        self._sync_size_controls()

        return card

    def _make_spin(
        self, minimum: int, maximum: int, value: int, label: str
    ) -> Gtk.SpinButton:
        spin = Gtk.SpinButton.new_with_range(minimum, maximum, 1)
        spin.set_value(value)
        spin.set_numeric(True)
        spin.set_wrap(False)
        spin.set_alignment(0.5)
        spin.get_style_context().add_class("timer-spin")
        spin.set_tooltip_text(label)
        spin.get_accessible().set_name(label)
        spin.connect("activate", self._on_start_clicked)
        return spin

    def _build_saved_section(self) -> Gtk.Widget:
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        section.set_margin_top(16)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="Saved timers")
        title.set_xalign(0.0)
        title.set_hexpand(True)
        title.get_style_context().add_class("section-title")
        header.pack_start(title, True, True, 0)
        self.saved_count = Gtk.Label(label="")
        self.saved_count.set_xalign(1.0)
        self.saved_count.get_style_context().add_class("section-meta")
        header.pack_end(self.saved_count, False, False, 0)
        section.pack_start(header, False, False, 0)

        self.saved_stack = Gtk.Stack()
        self.saved_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.saved_stack.set_transition_duration(120)
        self.saved_stack.set_vexpand(True)
        section.pack_start(self.saved_stack, True, True, 0)

        empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        empty.set_valign(Gtk.Align.CENTER)
        empty.set_halign(Gtk.Align.CENTER)
        empty.set_vexpand(True)
        empty.set_margin_bottom(24)
        empty_icon = Gtk.Image.new_from_icon_name(
            "alarm-symbolic", Gtk.IconSize.DIALOG
        )
        empty_icon.set_pixel_size(38)
        empty_icon.get_style_context().add_class("empty-icon")
        empty.pack_start(empty_icon, False, False, 0)
        empty_title = Gtk.Label(label="No saved timers yet")
        empty_title.get_style_context().add_class("empty-title")
        empty.pack_start(empty_title, False, False, 0)
        empty_sub = Gtk.Label(
            label="Set a name and duration above, then press Save to keep it here."
        )
        empty_sub.set_justify(Gtk.Justification.CENTER)
        empty_sub.set_max_width_chars(34)
        empty_sub.set_line_wrap(True)
        empty_sub.set_line_wrap_mode(Pango.WrapMode.WORD)
        empty_sub.get_style_context().add_class("empty-sub")
        empty.pack_start(empty_sub, False, False, 0)
        self.saved_stack.add_named(empty, "empty")

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_shadow_type(Gtk.ShadowType.NONE)
        scrolled.set_vexpand(True)
        scrolled.get_style_context().add_class("saved-scroll")
        self.saved_list = Gtk.ListBox()
        self.saved_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.saved_list.set_activate_on_single_click(False)
        self.saved_list.get_style_context().add_class("saved-list")
        scrolled.add(self.saved_list)
        self.saved_stack.add_named(scrolled, "list")

        return section

    def _refresh_saved_timers(self) -> None:
        if self.saved_list is None or self.saved_stack is None:
            return
        for row in self.saved_list.get_children():
            self.saved_list.remove(row)

        timers = self.store.timers
        for timer in timers:
            self.saved_list.add(self._make_saved_row(timer))
        self.saved_list.show_all()

        if self.saved_count is not None:
            count = len(timers)
            self.saved_count.set_text(
                "" if count == 0 else f"{count} saved"
            )
        self.saved_stack.set_visible_child_name("list" if timers else "empty")

    def _make_saved_row(self, timer) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_selectable(False)
        row.set_activatable(False)
        row.set_can_focus(False)
        row.set_margin_bottom(8)

        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        card.get_style_context().add_class("saved-card")

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        info.set_valign(Gtk.Align.CENTER)
        info.set_hexpand(True)
        name_label = Gtk.Label(label=timer.name)
        name_label.set_xalign(0.0)
        name_label.set_ellipsize(Pango.EllipsizeMode.END)
        name_label.set_tooltip_text(timer.name)
        name_label.get_style_context().add_class("timer-name")
        duration_label = Gtk.Label(label=format_duration(timer.seconds))
        duration_label.set_xalign(0.0)
        duration_label.get_style_context().add_class("timer-duration")
        info.pack_start(name_label, False, False, 0)
        info.pack_start(duration_label, False, False, 0)
        card.pack_start(info, True, True, 0)

        start_button = Gtk.Button(label="Start")
        start_button.get_style_context().add_class("row-start")
        start_button.set_valign(Gtk.Align.CENTER)
        start_button.set_tooltip_text(f"Start {timer.name}")
        start_button.connect(
            "clicked", lambda _button, t=timer: self._start_timer(t.name, t.seconds)
        )
        card.pack_start(start_button, False, False, 0)

        delete_button = Gtk.Button()
        delete_button.get_style_context().add_class("icon-btn")
        delete_button.set_relief(Gtk.ReliefStyle.NONE)
        delete_button.set_valign(Gtk.Align.CENTER)
        delete_button.set_tooltip_text(f"Delete {timer.name}")
        delete_button.get_accessible().set_name(f"Delete {timer.name}")
        delete_button.add(
            Gtk.Image.new_from_icon_name(
                "user-trash-symbolic", Gtk.IconSize.BUTTON
            )
        )
        delete_button.connect(
            "clicked", lambda _button, t=timer: self._delete_timer(t)
        )
        card.pack_start(delete_button, False, False, 0)

        row.add(card)
        return row

    # -- form actions ------------------------------------------------
    def _read_form(self) -> tuple[str, int] | None:
        if (
            self.name_entry is None
            or self.hours_spin is None
            or self.minutes_spin is None
            or self.seconds_spin is None
        ):
            return None
        for spin in (self.hours_spin, self.minutes_spin, self.seconds_spin):
            spin.update()
        try:
            total = make_duration(
                self.hours_spin.get_value_as_int(),
                self.minutes_spin.get_value_as_int(),
                self.seconds_spin.get_value_as_int(),
            )
        except ValueError as exc:
            self._show_status(str(exc), "error")
            return None
        return clean_name(self.name_entry.get_text()), total

    def _on_start_clicked(self, *_args: object) -> None:
        values = self._read_form()
        if values is None:
            return
        name, total = values
        self._start_timer(name, total)

    def _on_save_clicked(self, _button: Gtk.Button) -> None:
        values = self._read_form()
        if values is None:
            return
        name, total = values
        try:
            timer, updated = self.store.save(name, total)
        except StoreError as exc:
            self._show_status(str(exc), "error")
            return
        self._refresh_saved_timers()
        verb = "Updated" if updated else "Saved"
        self._show_status(
            f"{verb} “{timer.name}” ({format_duration(timer.seconds)}).", "ok"
        )

    def _delete_timer(self, timer) -> None:
        try:
            removed = self.store.delete(timer.id)
        except StoreError as exc:
            self._show_status(str(exc), "error")
            return
        if not removed:
            return
        self._refresh_saved_timers()
        self._show_status(f"Removed “{timer.name}”.", "ok")

    # -- overlay size ------------------------------------------------
    def _on_overlay_size_clicked(self, _button: Gtk.Button, size: str) -> None:
        self.set_overlay_size(size)

    def _sync_size_controls(self) -> None:
        for size, button in self._size_buttons.items():
            context = button.get_style_context()
            if size == self.overlay_size:
                if not context.has_class("selected"):
                    context.add_class("selected")
            elif context.has_class("selected"):
                context.remove_class("selected")

    def set_overlay_size(self, size: str) -> bool:
        """Persist and apply a new overlay size, updating any live overlay."""
        if size not in OVERLAY_SIZES:
            return False
        if size != self.overlay_size:
            try:
                self.settings.set_overlay_size(size)
            except StoreError as exc:
                if self.status_label is not None:
                    self._show_status(str(exc), "error")
                else:
                    print(f"Timer: {exc}", file=sys.stderr)
                return False
            self.overlay_size = size
        if size != "compact":
            self._expanded_overlay_size = size
        self._sync_size_controls()
        if self.overlay is not None:
            self.overlay.set_size(size)
        # Keep the label current even while the main window is hidden; the
        # 5-second timeout hides it as usual if the window stays hidden.
        if self.status_label is not None:
            self._show_status(f"Overlay size: {SIZE_LABELS[size]}.", "ok")
        return True

    def toggle_overlay_compact(self) -> None:
        """Overlay button: shrink to compact, or restore the previous size."""
        if self.overlay_size == "compact":
            target = self._expanded_overlay_size
        else:
            self._expanded_overlay_size = self.overlay_size
            target = "compact"
        self.set_overlay_size(target)

    def _start_timer(self, name: str, total: int) -> None:
        # Only one overlay exists; starting another timer replaces it.
        if self.overlay is not None:
            self._stop_overlay(quit_if_hidden=False)
        countdown = Countdown(name, total)
        overlay = TimerOverlay(self, countdown, self.overlay_size)
        self.overlay = overlay
        overlay.start()
        self._show_status(
            f"Started “{countdown.name}” — running in the top-right corner.", "ok"
        )

    # -- overlay lifecycle -------------------------------------------
    def dismiss_overlay(self) -> None:
        self._stop_overlay(quit_if_hidden=True)

    def _stop_overlay(self, *, quit_if_hidden: bool) -> None:
        overlay = self.overlay
        if overlay is None:
            return
        self.overlay = None
        overlay.close()
        if (
            quit_if_hidden
            and not self._shutting_down
            and (self.window is None or not self.window.get_visible())
        ):
            self.quit()

    # -- status line --------------------------------------------------
    def _show_status(self, text: str, kind: str) -> None:
        if self.status_label is None:
            return
        context = self.status_label.get_style_context()
        for css_class in ("ok", "error"):
            if context.has_class(css_class):
                context.remove_class(css_class)
        context.add_class(kind)
        self.status_label.set_text(text)
        self.status_label.show()
        self._clear_status_timeout()
        self._status_timeout = GLib.timeout_add_seconds(5, self._clear_status)

    def _clear_status(self) -> bool:
        self._status_timeout = 0
        if self.status_label is not None:
            self.status_label.hide()
        return False

    def _clear_status_timeout(self) -> None:
        if self._status_timeout:
            GLib.source_remove(self._status_timeout)
            self._status_timeout = 0

    # -- window lifecycle --------------------------------------------
    def _on_main_delete(self, *_args: object) -> bool:
        # Closing the main window while a timer runs only hides it; the
        # overlay stays alive. Clicking the overlay or launching the app
        # again brings this window back.
        if self.overlay is not None and self.window is not None:
            self.window.hide()
            return True
        return False

    def _on_main_destroy(self, _widget: Gtk.Widget) -> None:
        self._clear_status_timeout()
        self.window = None
        self.name_entry = None
        self.hours_spin = None
        self.minutes_spin = None
        self.seconds_spin = None
        self.status_label = None
        self.saved_list = None
        self.saved_count = None
        self.saved_stack = None
        self._size_buttons = {}


def main(argv: list[str] | None = None) -> int:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print(
            "Timer: no graphical display found "
            "(DISPLAY and WAYLAND_DISPLAY are not set).",
            file=sys.stderr,
        )
        return 1

    GLib.set_prgname("simple-timer")
    Gdk.set_program_class("Timer")

    store = TimerStore(default_data_path())
    settings = SettingsStore(default_settings_path())
    app = SimpleTimerApp(store, settings)
    return app.run(sys.argv if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
