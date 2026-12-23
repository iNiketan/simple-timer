# Timer

A tiny countdown timer for Ubuntu. Create a timer of any practical length
(hours, minutes, seconds), optionally save it, and run it in a compact panel
that floats above your other windows in the top-right corner. Both the main
window and the floating panel have rounded corners on all four sides, and the
panel can be resized between **Compact**, **Medium** and **Large** — even while
the countdown is running.

It is plain Python + GTK 3 using libraries that ship with Ubuntu — no Electron,
no bundled browser, no `pip install`, and no background service.

## Run it

```sh
./simple-timer
```

Or install it for the current user (adds a **Timer** icon to the app grid):

```sh
./install.sh
```

`install.sh` copies about 75 KB of app files into `~/.local/lib/simple-timer`,
creates `~/.local/bin/simple-timer`, and installs the desktop entry and icon.
No root access is needed. Saved timers are kept separately in
`~/.local/share/simple-timer`, so uninstalling never deletes them. Requirements,
already present on a standard Ubuntu desktop:

- `/usr/bin/python3`
- `python3-gi` and `gir1.2-gtk-3.0` (PyGObject + GTK 3)

If they are missing: `sudo apt install python3-gi gir1.2-gtk-3.0`.

Uninstall without touching your saved timers:

```sh
./install.sh --uninstall
```

## How it works

- **Create** — type a name, choose hours (0–999), minutes and seconds, and
  press **Start timer**. The name is optional and defaults to “Timer”.
- **Save** — press **Save** to keep the timer in the list below. Saving a name
  that already exists (ignoring case) updates that entry instead of creating a
  duplicate. Each saved row has a **Start** button and a trash button.
- **Overlay** — starting a timer opens a small always-on-top panel in the
  top-right corner of the primary monitor. It stays above normal windows, is
  visible on all workspaces, and stays out of the taskbar and window switcher.
  - **Resize** — pick **Compact**, **Medium** or **Large** under *Overlay size*
    in the main window. The selected size is saved for next time. While a timer
    runs, the magnifier button on the panel itself shrinks it to Compact and
    restores the previous size again. Resizing applies live, keeps a paused or
    finished state intact, and keeps the panel anchored to the top-right.
  - **Pause / Resume** freezes and continues the countdown.
  - **Restart** resets to the full duration and starts again immediately.
  - **×** stops the timer and closes the overlay.
  - When time is up, the panel turns green, shows **Time's up**, beeps three
    times, sends a desktop notification, and offers **Restart** / **Dismiss**.
  - Clicking the timer name or digits brings the main window back.
- **Main window** — rounded dark window; drag the title area to move it, use
  the title-bar buttons to minimise or close it.
- **Closing the main window while a timer runs** only hides it; the countdown
  keeps going. Stopping or dismissing the overlay then quits the app.
- **Launching Timer again** while it is running brings the main window back
  instead of starting a second copy.
- Only one countdown runs at a time. Starting another timer replaces the
  current overlay.

Saved timers live in `$XDG_DATA_HOME/simple-timer/timers.json`
(`~/.local/share/simple-timer/timers.json` by default) and the overlay size
preference lives in `$XDG_CONFIG_HOME/simple-timer/settings.json`
(`~/.config/simple-timer/settings.json`). Writes are atomic, so an interrupted
save cannot leave a half-written file.

## Always-on-top on Ubuntu

GNOME's native Wayland backend does not let an ordinary application window pin
itself above other windows. On Ubuntu, XWayland does honor that request. At
startup the app therefore checks for an X display and re-executes itself once
with `GDK_BACKEND=x11`; under a GNOME Wayland session that means the overlay
runs through XWayland while everything else stays native. On a pure X11
session it is simply a normal X11 app.

If there is no `DISPLAY` (a Wayland-only environment), the app still runs
natively, but it cannot force the overlay above other windows. Setting
`SIMPLE_TIMER_NATIVE=1` skips the XWayland re-exec if you prefer native
Wayland and can live without always-on-top.

## System design

Open [docs/system-design.html](docs/system-design.html) in a browser for a
full walkthrough of the architecture, countdown engine, overlay sizing,
rounded window layers, data formats, lifecycle flows and trade-offs.

## Design notes

Two shapes were considered:

1. **One monolithic script.** Smallest file count, but timing, persistence and
   GTK widgets would be entangled; testing a countdown would require a display,
   and save/delete bugs would hide behind UI code.
2. **Pure core + thin GTK shell.** `timer_core.py` owns formatting, validation,
   saved-timer persistence and a monotonic-clock `Countdown` state machine.
   `simple_timer.py` only renders state, runs the refresh tick and forwards
   user intents. This keeps each piece of state with one owner: the store owns
   presets, the countdown owns time, and the application owns the single
   overlay window.

Shape 2 was chosen. The whole app is still only a handful of small files.

| File | Responsibility |
| --- | --- |
| `timer_core.py` | Validation, formatting, JSON stores, countdown state machine |
| `simple_timer.py` | GTK 3 main window, overlay, controller/app lifecycle |
| `style.css` | Dark theme, rounded shell, overlay size presets |
| `simple-timer` | Shell launcher that resolves symlinks and picks system Python |
| `simple-timer.svg` | Custom app icon: a playful cat batting at a clock pendulum on an orange tile |

Timing is deadline-based (`time.monotonic()`), not tick-counting: pausing stores
the exact remaining time, resuming sets a new deadline, and the 200 ms UI tick
only refreshes the display. A delayed or missed tick therefore does not make
the timer drift.

## Tests

```sh
/usr/bin/python3 -m unittest discover -s tests -v
```

Covers formatting, input validation, atomic saves/upserts/deletes, corrupt and
invalid files, XDG path resolution, overlay-size persistence, and countdown
pause/resume/restart/finish behaviour using a fake clock.
