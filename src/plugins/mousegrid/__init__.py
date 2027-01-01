"""Mouse Grid Plugin - Voice-controlled mouse via GNOME Shell D-Bus extension.

Features:
- Chained numbers: "3 7 5" zooms three times in one utterance
- Repetition: "nudge up 5", "scroll down 3"
- Drag support: "mark" to start, "drag" to end
"""

import ast
import atexit
import json
import logging
import re
import subprocess
import time

from easyspeak.core import conversation
from easyspeak.core.i18n import translator
from easyspeak.core.tray import on_gnome

logger = logging.getLogger(__name__)

_ = translator(__file__)

NAME = "mousegrid"
LABEL = _("Mouse grid")
DESCRIPTION = "Voice-controlled mouse grid"
PRIORITY = 1

COMMANDS = [
    _("grid/mouse/pointer - show mouse grid"),
    _("grid on laptop/external - show grid on that screen"),
    _("next monitor/switch monitor - show grid on the next screen"),
    _("1-9 or chains like '3 7 5' - zoom to zone(s)"),
    _("up/down/left/right [N] - nudge position"),
    _("click - left click"),
    _("right click / double click / middle click"),
    _("scroll up/down/left/right [N]"),
    _("mark - start drag, drag - end drag"),
    _("again - reopen grid at last position"),
    _("close/cancel - hide grid"),
]

core = None
# When a lone "great" was last heard, and whether the user said "no" to opening
# the grid for it.
last_maybe_meant = None
declined = False
grid_active = False
grid_bounds = None
screen_size = None
monitor = None  # index of the screen last shown, None for the primary one
connector = ""  # its connectors, if the extension named them
last_bounds = None
last_screen = None  # the (monitor, screen_size, connector) last_bounds belongs to
drag_start = None

NUDGE_AMOUNT = 20

# Connectors a laptop's own panel is wired to
BUILT_IN = ("eDP-", "LVDS-", "DSI-")

# "Grid" and the words the speech model mishears it as.
GRID_TRIGGERS = {
    "grid",
    "grit",
    "grip",
    "great",
    "greed",
    "grade",
    "grad",
    "grill",
    "guild",
    "greet",
    "grin",
    "green",
    "grey",
    "gray",
    "grab",
    "grand",
    "greek",
    "grew",
    "crosshair",
}
# Names of the mouse pointer: a grid command on their own, as "mouse" or "mouse
# grid", but in a longer phrase, as "tiny cursor", they are another command's.
POINTER_WORDS = {"mouse", "pointer"}

# Words that may stand next to the trigger words in a grid command, as in "show
# the grid", and words that ask for the opposite.
GRID_FILLERS = {"show", "open", "the"}
# Words naming the screen to show it on, as in "grid on laptop".
SCREEN_WORDS = {"on", "laptop", "external"}
CLOSE_WORDS = {"close", "hide", "cancel"}

# How long, in seconds, a word that is small talk as much as a misheard "grid"
# is remembered: said again within it, the grid asks whether it was meant.
ASK_AGAIN_WITHIN = 60

# Number parsing - word to digit
WORD_TO_NUM = {
    "one": 1,
    "won": 1,
    "wan": 1,
    "two": 2,
    "to": 2,
    "too": 2,
    "tu": 2,
    "three": 3,
    "tree": 3,
    "free": 3,
    "four": 4,
    "for": 4,
    "fore": 4,
    "five": 5,
    "six": 6,
    "sex": 6,
    "seven": 7,
    "eight": 8,
    "ate": 8,
    "nine": 9,
    "nein": 9,
}

DIRECTIONS = {
    "up": ["up", "north", "top", "upper", "above"],
    "down": ["down", "south", "bottom", "lower", "below"],
    "left": ["left", "west", "lift", "let", "lef", "laughed", "loft"],
    "right": ["right", "east", "write", "rite", "wright"],
}


# This plugin drives the GNOME Shell extension over D-Bus (see dbus_call); core
# owns installing, refreshing, and enabling it (easyspeak.core.gnome_extension).


def setup(c):
    """Store the core reference for use by the plugin's handlers."""
    global core
    core = c


def host_run(cmd):
    """Run a command and capture its output (the plugin's own subprocess seam).

    A missing executable returns a failed result (returncode 1) rather than
    raising, so callers treat an absent `gdbus`—e.g. on a headless host such as
    WSL with no GNOME session—as a plain D-Bus failure. Without this the atexit
    cleanup would raise FileNotFoundError on exit.
    """
    try:
        return subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        logger.debug("Command not found: %s", exc)
        return subprocess.CompletedProcess(
            cmd, returncode=1, stdout="", stderr=str(exc)
        )


def dbus_call(method, *args):
    """Call a grid extension method over D-Bus; its reply text, None on failure."""
    cmd = [
        "gdbus",
        "call",
        "--session",
        "--dest",
        "org.gnome.Shell",
        "--object-path",
        "/org/easyspeak/Desktop",
        "--method",
        f"org.easyspeak.Desktop.{method}",
    ]
    cmd.extend(str(a) for a in args)
    result = host_run(cmd)
    return result.stdout if result.returncode == 0 else None


def parse_size(reply):
    """Return the (width, height) in a D-Bus reply like "(1920, 1200)", or None."""
    match = re.search(r"\((\d+),\s*(\d+)\)", reply or "")
    return (int(match[1]), int(match[2])) if match else None


def get_screen_size():
    """Get the primary screen's size from the extension (accurate for Wayland)."""
    size = parse_size(dbus_call("GetScreenSize"))
    if size:
        return size

    # Fallback to /sys/class/drm
    for card in [
        "card0-eDP-1",
        "card1-eDP-1",
        "card0-DP-1",
        "card1-DP-1",
        "card0-HDMI-A-1",
        "card1-HDMI-A-1",
    ]:
        result = host_run(["cat", f"/sys/class/drm/{card}/modes"])
        if result.returncode == 0 and result.stdout.strip():
            match = re.match(r"(\d+)x(\d+)", result.stdout.strip().split("\n")[0])
            if match:
                return int(match.group(1)), int(match.group(2))
    return 1920, 1080


def _release_pending_drag():
    """Release a drag left in progress, so no exit path leaves the button down.

    `mark` presses the primary button and holds it while the user navigates to the
    drop target. Every way out of grid mode other than `drag` — closing, clicking,
    the new idle timeout, a tray sleep — returned without a matching release, which
    left the primary button pressed compositor-wide and turned every subsequent
    pointer move into a drag.
    """
    global drag_start
    if drag_start is None:
        return
    logger.debug("  → Releasing drag left in progress")
    # After close_grid() there are no bounds to take a centre from; releasing at
    # the press point is the least surprising fallback.
    x, y = get_center() or drag_start
    dbus_call("EndDrag", x, y)
    drag_start = None


def cleanup():
    """Hide the grid on interpreter exit so no overlay is left on screen."""
    _release_pending_drag()
    dbus_call("Hide")


atexit.register(cleanup)


def parse_number_sequence(text):
    """Extract ALL numbers from text as a sequence.

    '3 7 5' -> [3, 7, 5].
    """
    # Replace word numbers with digits
    text_lower = text.lower()
    for word, num in WORD_TO_NUM.items():
        text_lower = re.sub(rf"\b{word}\b", str(num), text_lower)

    # Extract all single digits (grid zones are 1-9)
    return [int(char) for char in text_lower if char.isdigit() and char != "0"]


def parse_count(text):
    """Extract a repeat count (for nudge/scroll).

    Returns single number or 1.
    """
    text_lower = text.lower()
    for word, num in WORD_TO_NUM.items():
        text_lower = re.sub(rf"\b{word}\b", str(num), text_lower)

    match = re.search(r"\b(\d+)\b", text_lower)
    if match:
        return min(int(match.group(1)), 20)
    return 1


def parse_direction(text):
    """Return the direction (up/down/left/right) named in text, or None."""
    for direction, words in DIRECTIONS.items():
        for word in words:
            if word in text:
                return direction
    return None


def parse_screen(text):
    """Return the screen named in text ("next", "laptop" or "external"), or None."""
    if re.search(r"\b(next|switch|swap) (monitor|screen|display)s?\b", text):
        return "next"
    match = re.search(r"\b(laptop|external)\b", text)
    return match and match[1]


def get_center():
    """Return the (x, y) center of the current grid cell, or None if no grid."""
    if not grid_bounds:
        return None
    x, y, w, h = grid_bounds
    return x + w // 2, y + h // 2


# === Grid Operations ===


def open_grid(core, index=None):
    """Show the full grid on a screen, the primary one by default; True if shown.

    On failure it says why, and a grid that is already open stays as it is.
    """
    global grid_active, grid_bounds, screen_size, monitor, connector

    if index is None:
        size = get_screen_size()
        reply = dbus_call("Show", *size)
    else:
        reply = dbus_call("ShowOnMonitor", index)
        size = parse_size(reply)
    if reply is None:
        report_grid_unavailable(core)
        return False
    if size == (0, 0):  # unplugged since it was listed or last used
        core.speak(_("I can't find that screen."))
        return False

    monitor, screen_size, connector = index, size, ""
    grid_bounds = (0, 0, *size)
    grid_active = True
    logger.info("Grid shown (%sx%s)", *size)
    return True


def show_grid():
    """Show the full-screen grid overlay (no-op if it is already active)."""
    if not grid_active and open_grid(core):
        core.speak(_("Grid"))


def find_screen(target, screens):
    """Return the "next", "laptop" or "external" one of screens, or None."""
    if target == "next":
        if len(screens) < 2:
            return None
        current = monitor
        if current is None:
            current = next((s["index"] for s in screens if s["primary"]), 0)
        return screens[(current + 1) % len(screens)]
    for screen in screens:
        # Mirrored monitors share a screen, which then lists all their connectors.
        names = screen["connector"].split()
        built_in = any(name.startswith(BUILT_IN) for name in names)
        if names and built_in == (target == "laptop"):
            return screen
    return None


def list_screens(core):
    """The screens the extension reports, or None after saying it can't."""
    reply = dbus_call("GetMonitors")
    if reply is None:
        report_grid_unavailable(core)
        return None
    # gdbus prints a tuple holding one quoted string, in Python's own syntax.
    return json.loads(ast.literal_eval(reply)[0])


def show_on_screen(target, core):
    """Show the grid on the "next", "laptop" or "external" screen, or say why not."""
    global connector

    screens = list_screens(core)
    if screens is None:
        return
    found = find_screen(target, screens)
    if found:
        if not open_grid(core, found["index"]):
            return
        connector = found["connector"]
        if target == "external":
            # Without its number, which grid mode would hear as a zone.
            name = found["connector"].split()[0].rstrip("-0123456789")
            core.speak(_("Grid on {screen}").format(screen=name))
        else:
            core.speak(_("Grid"))
    elif len(screens) < 2:
        # "single", not "one": grid mode would hear that as a zone.
        core.speak(_("I only see a single screen."))
    elif not all(s["connector"] for s in screens):
        core.speak(_("I can't tell the screens apart."))
    else:
        core.speak(_("I can't find that screen."))


def reopen_grid(core):
    """Show the grid again at its last place, on the same screen if still there.

    A screen the extension named is looked up by name, since the others move up
    in its place when one is unplugged.
    """
    global grid_bounds, connector

    index, size, name = last_screen
    if name:
        screens = list_screens(core)
        if screens is None:
            return
        index = next((s["index"] for s in screens if s["connector"] == name), None)
        if index is None:
            core.speak(_("I can't find that screen."))
            return
    if not open_grid(core, index):
        return
    connector = name
    if screen_size == size:  # else another screen has taken its place
        grid_bounds = last_bounds
        dbus_call("Update", *last_bounds)
    core.speak(_("Grid"))
    logger.info("Grid reopened at last position")
    listen_for_grid_commands(core)


def report_grid_unavailable(core):
    """Tell the user the grid couldn't be shown, and the likely reason."""
    if on_gnome():
        logger.warning("Failed to show the grid. Is the EasySpeak extension enabled?")
        core.speak(_("I couldn't show the grid. Is the EasySpeak extension enabled?"))
    else:
        logger.warning("The mouse grid needs GNOME and EasySpeak's Shell extension.")
        core.speak(_("The mouse grid only works on GNOME so far."))


def close_grid():
    """Hide the grid overlay and clear its bounds."""
    global grid_active, grid_bounds
    dbus_call("Hide")
    grid_active = False
    grid_bounds = None


def leave_grid():
    """Forget the grid an action closes, keeping its place for "again"."""
    global grid_active, grid_bounds, last_bounds, last_screen
    last_bounds, last_screen = grid_bounds, (monitor, screen_size, connector)
    grid_active = False
    grid_bounds = None


def update_grid(zone):
    """Zoom to a single zone.

    Returns True if successful.
    """
    global grid_bounds

    if not grid_active or not grid_bounds:
        return False

    x, y, w, h = grid_bounds
    zone_w, zone_h = w // 3, h // 3

    zone_map = {
        1: (0, 0),
        2: (1, 0),
        3: (2, 0),  # top row
        4: (0, 1),
        5: (1, 1),
        6: (2, 1),  # middle row
        7: (0, 2),
        8: (1, 2),
        9: (2, 2),  # bottom row
    }

    if zone not in zone_map:
        return False

    col, row = zone_map[zone]
    new_x = x + col * zone_w
    new_y = y + row * zone_h

    # Only clamp if actually going off-screen (shouldn't happen, but safety)
    new_x = max(new_x, 0)
    new_y = max(new_y, 0)
    if new_x + zone_w > screen_size[0]:
        new_x = screen_size[0] - zone_w
    if new_y + zone_h > screen_size[1]:
        new_y = screen_size[1] - zone_h

    grid_bounds = (new_x, new_y, zone_w, zone_h)

    cx, cy = get_center()
    logger.debug("  → Zone %s: %sx%s center=(%s, %s)", zone, zone_w, zone_h, cx, cy)
    return dbus_call("Update", new_x, new_y, zone_w, zone_h) is not None


def process_zones(zones):
    """Process a sequence of zones.

    'three seven five' zooms 3 times.
    """
    for zone in zones:
        update_grid(zone)


# === Click Operations ===


def do_click(click_type="click"):
    """Click at the current cell center and close the grid; False if no grid."""
    center = get_center()
    if not center:
        return False

    cx, cy = center
    leave_grid()

    method_map = {
        "click": "Click",
        "double": "DoubleClick",
        "right": "RightClick",
        "middle": "MiddleClick",
    }

    return dbus_call(method_map.get(click_type, "Click"), cx, cy) is not None


def do_scroll(direction, count=1):
    """Scroll `count` steps at the current cell center; False if no grid."""
    center = get_center()
    if not center:
        return False

    cx, cy = center
    leave_grid()

    logger.debug("  → Scroll %s x%s", direction, count)
    return dbus_call("Scroll", cx, cy, direction, count) is not None


def nudge_grid(direction, count=1):
    """Shift the current cell `count` steps in a direction; False if no grid."""
    global grid_bounds

    if not grid_bounds:
        return False

    x, y, w, h = grid_bounds
    amount = NUDGE_AMOUNT * count

    if direction == "up":
        y = max(0, y - amount)
    elif direction == "down":
        y = min(screen_size[1] - h, y + amount)
    elif direction == "left":
        x = max(0, x - amount)
    elif direction == "right":
        x = min(screen_size[0] - w, x + amount)

    grid_bounds = (x, y, w, h)
    cx, cy = get_center()
    logger.debug("  → Nudge %s x%s: center=(%s, %s)", direction, count, cx, cy)
    return dbus_call("Update", x, y, w, h) is not None


def start_drag():
    """Press at the current cell center and reset the grid to full screen.

    Leaves a drag in progress so a later [`end_drag`][plugins.mousegrid.end_drag]
    releases at the new target. False if no grid is active.
    """
    global drag_start, grid_bounds
    center = get_center()
    if not center:
        return False
    drag_start = center
    logger.debug("  → Drag start: %s", center)
    dbus_call("StartDrag", center[0], center[1])

    # Reset grid to full screen so user can navigate to destination
    grid_bounds = (0, 0, screen_size[0], screen_size[1])
    dbus_call("Update", 0, 0, screen_size[0], screen_size[1])
    logger.debug("  → Grid reset - navigate to drop location")
    return True


def end_drag():
    """Release a drag and close the grid.

    Releases a drag started by [`start_drag`][plugins.mousegrid.start_drag].
    False if no drag is in progress or no grid is active.
    """
    global drag_start
    if not drag_start:
        logger.debug("  → No drag in progress")
        return False
    center = get_center()
    if not center:
        return False
    logger.debug("  → Drag end: %s", center)
    dbus_call("EndDrag", center[0], center[1])
    leave_grid()
    drag_start = None
    return True


# === Main Handler ===


def words_in(cmd):
    """The words of `cmd` in lower case, without the punctuation between them."""
    return re.findall(r"[\w'-]+", cmd.lower())


def handle(cmd, core):
    """Show or reopen the grid for a phrase of grid words, then enter grid mode.

    "Grid", "mouse grid" or "show the grid" open it, and "close the grid" while
    it isn't open does nothing. A misheard "grid" in a longer phrase is left to
    `handle_unclaimed`, after the other plugins, and a name of the pointer in one
    is another command's, so "tiny cursor" changes the cursor size. Returns None
    for commands that don't open the grid.
    """
    global grid_bounds

    words = words_in(cmd)
    screen = parse_screen(" ".join(words))

    # "Again" - reopen at last position
    if (
        not screen
        and any(w in words for w in ["again", "repeat", "reopen"])
        and last_bounds
    ):
        reopen_grid(core)
        return True

    if screen == "next":
        enter_grid(core, screen)
        return True
    said = set(words)
    triggers = GRID_TRIGGERS | POINTER_WORDS
    if triggers & said and said <= triggers | GRID_FILLERS | SCREEN_WORDS | CLOSE_WORDS:
        if CLOSE_WORDS & said:
            return True
        if not conversation.is_small_talk(cmd):
            enter_grid(core, screen)
            return True

    return None


def handle_unclaimed(cmd, core):
    """Open the grid for a misheard "grid" in what no plugin took, as "the grit".

    A trigger word that is small talk too, as a lone "great", only gets the
    question whether the grid was meant, when it's said again within
    ASK_AGAIN_WITHIN seconds and the user hasn't said "no" to that before.
    """
    global last_maybe_meant

    words = set(words_in(cmd))
    if not GRID_TRIGGERS & words or CLOSE_WORDS & words:
        return None
    if not conversation.is_small_talk(cmd):
        enter_grid(core)
        return True
    if declined:
        return None
    now = time.time()
    if last_maybe_meant is None or now - last_maybe_meant > ASK_AGAIN_WITHIN:
        last_maybe_meant = now
        return None
    last_maybe_meant = None
    core.ask(_("Did you mean the mouse grid?"), lambda: enter_grid(core), decline)
    return True


def decline():
    """Don't ask again whether a lone "great" meant the grid."""
    global declined
    declined = True


def enter_grid(core, screen=None):
    """Show the grid, on the named `screen` if any, and take grid commands."""
    if screen:
        show_on_screen(screen, core)
    else:
        show_grid()
    listen_for_grid_commands(core)


def listen_for_grid_commands(core):
    """Handle grid commands until the grid closes or the mode ends.

    Core owns the listening loop (see
    [`listen_modal`][core.main.EasySpeak.listen_modal]) so the tray stays responsive
    while the grid holds the microphone, and an
    unattended grid times out instead of trapping the session. Any drag still in
    progress is released on the way out, so a timeout can't leave the mouse button
    held down.
    """
    global grid_active, drag_start

    if not grid_active:
        return  # the grid never opened (no extension); nothing to listen for

    logger.info("Grid mode: say numbers (e.g. '3 7 5'), nudge, scroll, click, close")

    try:
        _run_grid_mode(core)
    finally:
        _release_pending_drag()
        if grid_active:
            logger.debug("  → Hiding grid left open by an ended mode")
            close_grid()


def _run_grid_mode(core):
    """Dispatch one grid command per utterance until the mode ends."""
    global grid_active, drag_start

    for spoken in core.listen_modal(
        "grid",
        prompt=(
            "one two three four five six seven eight nine click double "
            "right scroll nudge up down left right close cancel mark drag "
            "next monitor switch screen laptop external"
        ),
        timeout=10,
        idle_timeout=30,
    ):
        cmd_lower = spoken.lower()
        logger.debug("  ← %s", cmd_lower)

        # === Exit ===
        if any(
            w in cmd_lower
            for w in [
                "close",
                "cancel",
                "escape",
                "exit",
                "hide",
                "stop",
                "done",
                "quit",
            ]
        ):
            close_grid()
            core.speak(_("Grid closed"))
            logger.info("Grid closed")
            return

        # === Other screen ===
        # Before the nudges, as "laptop" contains "top".
        screen = parse_screen(cmd_lower)
        if screen:
            show_on_screen(screen, core)
            continue

        # === Drag ===
        if "mark" in cmd_lower:
            start_drag()
            # "Holding", not "Marked": grid mode is still listening and "mark"
            # inside the reply would start a second drag.
            core.speak(_("Holding"))
            continue
        if "drag" in cmd_lower and drag_start:
            end_drag()
            core.speak(_("Dropped"))
            return

        # === Scroll ===
        if "scroll" in cmd_lower:
            direction = parse_direction(cmd_lower)
            if direction:
                do_scroll(direction, parse_count(cmd_lower))
                core.speak(_("Scrolled"))
                return
            continue

        # === Clicks ===
        has_click = "click" in cmd_lower

        if "double" in cmd_lower:
            do_click("double")
            core.speak(_("Double clicked"))
            return
        if "middle" in cmd_lower:
            do_click("middle")
            core.speak(_("Middle clicked"))
            return
        if has_click and any(
            w in cmd_lower for w in ["right", "write", "rite", "wright"]
        ):
            do_click("right")
            core.speak(_("Right clicked"))
            return
        if has_click:
            do_click("click")
            core.speak(_("Clicked"))
            return

        # === Nudge ===
        direction = parse_direction(cmd_lower)
        if direction and not has_click:
            nudge_grid(direction, parse_count(cmd_lower))
            continue

        # === Zone numbers (chained) ===
        zones = parse_number_sequence(cmd_lower)
        if zones:
            logger.debug("  → Zones: %s", zones)
            process_zones(zones)
            continue

        # Anything else is another plugin's, as "tiny cursor", and the grid stays.
        if not core.route_command(spoken, skip=NAME) or core.exit_requested:
            return
