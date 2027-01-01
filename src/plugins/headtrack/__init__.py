"""Head Tracking Plugin - Cursor control via SixDRepNet.

Uses a 6D rotation representation for smooth head pose estimation.
"""

import ast
import atexit
import contextlib
import fcntl
import importlib.util
import itertools
import json
import logging
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from easyspeak.core.config import MODELS_DIR
from easyspeak.core.i18n import translator
from easyspeak.core.settings import Settings
from easyspeak.core.settings_dialog import SettingsDialog, choice, slider, switch
from easyspeak.core.tray import on_gnome

logger = logging.getLogger(__name__)

_ = translator(__file__)

NAME = "headtrack"
LABEL = _("Head tracking")
DESCRIPTION = "Head tracking for cursor control"
SETTINGS = _("Head tracking settings")
PRIORITY = 0

COMMANDS = [
    _("start tracking, head tracking - begin head tracking"),
    _("stop tracking, stop head tracking - end tracking"),
    _("freeze - lock cursor position"),
    _("go - resume tracking"),
    _("nudge up/down/left/right - fine tune position"),
    _("click - left click at cursor"),
    _("double click - double click"),
    _("right click - right click"),
    _("recalibrate - reset center position"),
    _("faster / slower, much faster / much slower - cursor speed"),
    _("next camera, camera two - switch the camera"),
    _("tracking settings, close, done - show or close the settings window"),
    _("always show, don't always show - open the settings window on every start"),
    _("show trail, hide trail - mark where the cursor moves"),
]

settings = Settings(NAME)

core = None
tracking_active = False
in_tracking_mode = False
tracking_thread = None
stop_event = threading.Event()
tracking_started = threading.Event()
preview_thread = None
preview_stop = threading.Event()
start_failure = None
STARTUP_TIMEOUT = 60.0
cursor_x = 960
cursor_y = 540
frozen = False
NUDGE_AMOUNT = 15
# Seconds between readings of the screen layout, for screens plugged in or out.
LAYOUT_REFRESH = 5
# Until a move fails: an extension updated since login still runs its old version.
pointer_spans_screens = True

VIDEO_DEVICES = Path("/sys/class/video4linux")
DEVICE_FILES = Path("/dev")

# Asks a camera for one of its picture formats (VIDIOC_ENUM_FMT).
LIST_FORMAT = 0xC0405602
VIDEO_CAPTURE = 1
# Infrared cameras, e.g. for face login, offer only grey pictures.
GREY_FORMATS = {"GREY", "Y10 ", "Y12 ", "Y16 "}

# The camera picture in the settings window: its size in pixels, and how long
# to wait at least between two pictures.
PREVIEW_SIZE = 320
PREVIEW_INTERVAL = 0.03
# How often, in seconds, the window looks for cameras plugged in or out.
CAMERA_LOOK_INTERVAL = 1.0

# A camera behind a closed cover or laptop lid sends nearly black pictures: their
# average brightness, from 0 to 255, stays below this.
DARK_LEVEL = 10
# How many dark pictures or failed reads in a row, about a second's worth, before
# the user is told.
TROUBLE_FRAMES = 30

SPEED_STEP = 1.25
BIG_SPEED_STEP = 2.0
MIN_SPEED = 0.1
MAX_SPEED = 10.0

# Head turn to cursor travel, as a share of half the screen per squared degree.
# At speed 1 these move the cursor as the old fixed 40 and 25 pixels per degree
# did on a 1920x1080 screen, and as far across any other screen.
GAIN_X = 1 / 72
GAIN_Y = 1 / 65

SPOKEN_NUMBERS = {
    "one": 1,
    "two": 2,
    "to": 2,
    "too": 2,
    "three": 3,
    "four": 4,
    "for": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
}


def cameras():
    """Every camera's streaming node, as `(index, name)` pairs, lowest first.

    One camera owns several `/dev/video*` nodes; the kernel numbers them within
    the device and only node 0 streams video, so the rest are skipped. So are
    infrared cameras, which tracking can't use. A USB camera's name is the one
    it gives itself, as the kernel's is cut short.
    """
    found = []
    for device in VIDEO_DEVICES.glob("video*"):
        try:
            if int((device / "index").read_text().strip()) != 0:
                continue
            name = (device / "name").read_text().strip()
            index = int(device.name.removeprefix("video"))
        except (OSError, ValueError):
            continue
        if is_infrared(index):
            continue
        with contextlib.suppress(OSError):
            name = (device / "device" / "interface").read_text().strip() or name
        found.append((index, name))
    return sorted(found)


def picture_formats(index):
    """The picture formats camera `index` offers, by their four-letter codes."""
    formats = []
    try:
        with (DEVICE_FILES / f"video{index}").open("rb", buffering=0) as device:
            while True:
                query = bytearray(64)
                struct.pack_into("II", query, 0, len(formats), VIDEO_CAPTURE)
                fcntl.ioctl(device, LIST_FORMAT, query)
                formats.append(query[44:48].decode("ascii", "replace"))
    except OSError:
        return formats


def is_infrared(index):
    """Whether camera `index` is an infrared one, as it offers only grey pictures."""
    formats = picture_formats(index)
    return bool(formats) and set(formats) <= GREY_FORMATS


def camera_id(index, name):
    """What identifies a camera across boots and docks, unlike its device number.

    For a USB camera that is its maker, model and serial number, plus the
    interface, as one device may hold two cameras, e.g. a laptop's normal and
    infrared ones. Any other camera is known by its name.
    """
    interface = (VIDEO_DEVICES / f"video{index}" / "device").resolve()
    usb = interface.parent
    try:
        vendor = (usb / "idVendor").read_text().strip()
        product = (usb / "idProduct").read_text().strip()
        number = (interface / "bInterfaceNumber").read_text().strip()
    except OSError:
        return name
    try:
        serial = (usb / "serial").read_text().strip()
    except OSError:
        serial = ""
    return f"usb-{vendor}:{product}-{serial}-{number}"


def known_cameras():
    """The cameras the user has tracked with, most recently used first."""
    return [line for line in (settings.get("cameras") or "").splitlines() if line]


def remember_camera(identity):
    """Make `identity` the camera tried first next time, keeping the others known."""
    others = [known for known in known_cameras() if known != identity]
    if [identity, *others] != known_cameras():
        settings.set("cameras", "\n".join([identity, *others]))


def choose_camera():
    """The camera to open, as `(index, identity)`.

    That is the most recently used of the connected cameras, else the first one
    connected. `EASYSPEAK_CAMERA`, a device number, overrides both.
    """
    found = [(index, camera_id(index, name)) for index, name in cameras()]
    override = os.environ.get("EASYSPEAK_CAMERA", "").strip()
    if override:
        try:
            index = int(override)
        except ValueError:
            logger.warning("EASYSPEAK_CAMERA is not a camera number: %s", override)
        else:
            return index, dict(found).get(index, str(index))
    if not found:
        return 0, None
    for known in known_cameras():
        for index, identity in found:
            if identity == known:
                return index, identity
    return found[0]


def switch_camera(number=None):
    """Track with camera `number` as listed by `cameras`, or the next one.

    Returns the reply to speak, which never starts with "camera" or says "next
    camera", so hearing it back changes nothing. The tracking loop sees the
    choice and switches.
    """
    found = cameras()
    if number is None:
        if len(found) < 2:
            return _("There's only one camera.")
        _index, current = choose_camera()
        ids = [camera_id(index, name) for index, name in found]
        number = (ids.index(current) + 1 if current in ids else 0) % len(found) + 1
    if not 1 <= number <= len(found):
        return _("There's no camera {number}.").format(number=number)
    index, name = found[number - 1]
    remember_camera(camera_id(index, name))
    return _("Switched to {name}.").format(name=name)


def speed():
    """How fast the cursor follows the head, 1 being the default."""
    return settings.get_float("speed", 1.0)


def change_speed(factor):
    """Multiply the cursor speed by `factor`, within limits; returns the reply.

    Tracking keeps listening, so no reply contains a word that changes the speed.
    """
    new = round(min(MAX_SPEED, max(MIN_SPEED, speed() * factor)), 3)
    if new == speed():
        return (
            _("That's the highest speed.")
            if factor > 1
            else _("That's the lowest speed.")
        )
    settings.set("speed", new)
    return _("Speed increased.") if factor > 1 else _("Speed reduced.")


def always_show():
    """Whether the settings window opens each time tracking starts."""
    return settings.get_bool("always_show", default=True)


def set_always_show(value):
    """Open the settings window each time tracking starts, or not; returns the reply.

    Tracking keeps listening, so neither reply contains the words that set this.
    """
    settings.set("always_show", value)
    return (
        _("The window will open each time tracking starts.")
        if value
        else _("The window will open only when you ask for it.")
    )


def trail():
    """Whether dots that fade mark where the cursor goes while tracking."""
    return settings.get_bool("trail", default=True)


def set_trail(value):
    """Mark where the cursor goes, or not; returns the reply.

    Tracking keeps listening, so neither reply contains the word that sets this.
    """
    settings.set("trail", value)
    if tracking_active:
        dbus_call("ShowTrail" if value else "HideTrail")
    return (
        _("The cursor leaves a track.") if value else _("The cursor leaves no track.")
    )


def setting_controls():
    """The settings window's controls, showing the choices in effect."""
    found = cameras()
    _index, current = choose_camera()
    ids = [camera_id(index, name) for index, name in found]
    controls = []
    if found:
        options = [f"{number}. {name}" for number, (_i, name) in enumerate(found, 1)]
        picked = ids.index(current) if current in ids else 0
        controls.append(choice("camera", _("Camera"), options, picked))
    controls.append(slider("speed", _("Cursor speed"), MIN_SPEED, MAX_SPEED, speed()))
    controls.append(switch("trail", _("Show where the cursor moves"), trail()))
    controls.append(
        switch(
            "always_show",
            _("Show this window before starting"),
            always_show(),
            _("Change this in the Settings anytime") if tracking_active else "",
        )
    )
    return controls


def change_setting(key, value):
    """Apply a change the user made in the settings window."""
    if key == "camera":
        switch_camera(int(value) + 1)
    elif key == "speed":
        settings.set("speed", round(min(MAX_SPEED, max(MIN_SPEED, float(value))), 3))
    elif key == "always_show":
        settings.set("always_show", bool(value))
    elif key == "trail":
        set_trail(bool(value))


def cancel_tracking():
    """Stop tracking, as the settings window's cancel button asks."""
    if tracking_active:
        stop_tracking()


dialog = SettingsDialog(
    _("Head tracking"),
    change_setting,
    picture=_("Starting camera…"),
    on_cancel=cancel_tracking,
)

HELP_WHILE_TRACKING = _(
    'Look at the middle of the screen and say "start tracking" or "cancel". To '
    'adjust, say "next camera", "faster" or "slower".'
)
HELP_BEFORE_TRACKING = _('Say "start tracking" to begin.')


def show_settings():
    """Open the settings window, or bring it up to date; False if it can't open."""
    if tracking_active:
        dialog.description = HELP_WHILE_TRACKING
        dialog.button = _("Start tracking")
        dialog.cancel = _("Cancel")
    else:
        dialog.description = HELP_BEFORE_TRACKING
        dialog.button = dialog.cancel = ""
    return dialog.open(setting_controls())


def settings_available():
    """Whether head tracking is installed and works here, so its settings are of use.

    It moves the cursor through the EasySpeak extension, which runs only in GNOME
    Shell.
    """
    return on_gnome() and all(
        importlib.util.find_spec(name) for name in ("cv2", "sixdrepnet")
    )


def open_settings():
    """Open the settings window, as asked from the Settings or the tray menu."""
    global preview_thread
    if not show_settings():
        core.speak(_("Sorry, the settings window couldn't open."))
    elif not tracking_active and not (preview_thread and preview_thread.is_alive()):
        preview_stop.clear()
        preview_thread = threading.Thread(target=run_preview, daemon=True)
        preview_thread.start()


def stop_preview():
    """End the camera picture shown before tracking, freeing the camera."""
    preview_stop.set()
    if preview_thread is not None:
        preview_thread.join(timeout=2.0)


def run_preview():
    """Show what the camera sees in the settings window, before tracking starts.

    That lets the user pick a camera and place it. Cameras plugged in or out
    meanwhile show up in the window at once. It ends once the window closes or
    tracking starts, which needs the camera for itself.
    """
    try:
        import cv2
    except ImportError:
        logger.warning("Head tracking isn't installed; there's no camera picture.")
        return
    listed = cap = camera = picked = None
    next_look = 0.0
    misses = dark = 0
    while dialog.is_open() and not preview_stop.is_set():
        if time.monotonic() >= next_look:
            next_look = time.monotonic() + CAMERA_LOOK_INTERVAL
            found = cameras()
            if found != listed:
                if listed is not None:
                    dialog.update(setting_controls())
                if not found:
                    dialog.show_notice(_("No camera found. Connect a camera."))
                listed = found
                camera = None
        if not listed:
            time.sleep(CAMERA_LOOK_INTERVAL)
            continue
        if camera is None or known_cameras()[:1] != picked:
            picked = known_cameras()[:1]
            index, chosen = choose_camera()
            if chosen != camera or cap is None:
                if cap is not None:
                    cap.release()
                cap = open_camera(cv2, index)
                camera = chosen
                misses = dark = 0
        ret, frame = cap.read()
        if not ret:
            misses += 1
            if misses == TROUBLE_FRAMES:
                report_trouble(
                    _("The camera stopped sending pictures."),
                    _("Check that it's connected."),
                )
            time.sleep(0.033)
            continue
        misses = 0
        if frame is None:
            dark = 0
            report_damage(cap)
            continue
        frame = cv2.flip(frame, 1)
        if is_dark(frame):
            dark += 1
            if dark == TROUBLE_FRAMES:
                report_trouble(
                    _("The camera only sees darkness."),
                    _("Open its cover or the laptop lid."),
                )
            continue
        dark = 0
        picture = preview(cv2, frame)
        if picture:
            dialog.show_picture(picture)
    if cap is not None:
        cap.release()


def new_setup():
    """Whether cameras are connected, but none was used for tracking before."""
    found = [camera_id(index, name) for index, name in cameras()]
    return bool(found) and not set(found) & set(known_cameras())


def spoken_number(word):
    """The number a spoken word or digits stand for, or None."""
    return int(word) if word.isdigit() else SPOKEN_NUMBERS.get(word)


def open_camera(cv2, index):
    """Open camera `index` for tracking, at a size the model handles quickly.

    The pictures come compressed: uncompressed ones take most of what a USB 2
    hub can carry, e.g. one in a monitor, and arrive scrambled when it falls
    short.
    """
    cap = cv2.VideoCapture(index)
    mjpg = cv2.VideoWriter_fourcc(*"MJPG")
    cap.set(cv2.CAP_PROP_FOURCC, mjpg)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_FPS, 30)
    return Camera(cv2, cap, compressed=cap.get(cv2.CAP_PROP_FOURCC) == mjpg)


# A JPEG image's restart markers, which count from 0 to 7 over and over.
RESTART_MARKER = re.compile(rb"\xff[\xd0-\xd7]")


def scan_start(data):
    """Where the picture itself starts in the JPEG image `data`; None if it's missing.

    It follows the header, whose parts each say how long they are, as they may
    hold any bytes, also ones that look like restart markers.
    """
    at = 2
    while data[at : at + 1] == b"\xff":
        marker = data[at + 1 : at + 2]
        if marker == b"\xff":
            at += 1
            continue
        length = int.from_bytes(data[at + 2 : at + 4], "big")
        if length < 2:
            return None
        at += 2 + length
        if marker == b"\xda":
            return at
    return None


def whole_jpeg(data):
    """Whether the JPEG image `data` arrived whole, without a piece missing.

    It starts and ends as a JPEG image does, and the restart markers in the
    picture, if it has any, come in order. A camera whose connection drops
    pieces sends images with gaps, which would show as stripes. Cameras send
    the picture in one go, a single scan, with no header parts in between.
    """
    if not data.startswith(b"\xff\xd8") or not data.rstrip(b"\0").endswith(b"\xff\xd9"):
        return False
    start = scan_start(data)
    if start is None:
        return False
    found = RESTART_MARKER.finditer(data, start)
    markers = (match[0][1] - 0xD0 for match in found)
    return all(marker == count % 8 for count, marker in enumerate(markers))


class Camera:
    """A camera opened with OpenCV, which leaves out pictures that arrive damaged.

    OpenCV would unpack a damaged compressed picture as far as it goes and fill
    in the rest, so the camera's pictures are checked before they are unpacked.
    """

    def __init__(self, cv2, cap, compressed):
        """Read from `cap`, checking its pictures if they come `compressed`."""
        self.cv2 = cv2
        self.cap = cap
        self.compressed = bool(compressed) and cap.set(cv2.CAP_PROP_CONVERT_RGB, 0)
        self.pictures = self.damaged = 0
        self.reported = False

    def isOpened(self):  # noqa: N802 - as OpenCV's VideoCapture calls it
        """Whether the camera opened."""
        return self.cap.isOpened()

    def release(self):
        """Free the camera."""
        self.cap.release()

    def read(self):
        """(True, picture) or (False, None), as OpenCV's; picture None if damaged."""
        ret, frame = self.cap.read()
        if not ret or not self.compressed:
            return ret, frame
        self.pictures += 1
        picture = None
        if whole_jpeg(frame.tobytes()):
            picture = self.cv2.imdecode(frame, self.cv2.IMREAD_COLOR)
        if picture is None:
            self.damaged += 1
        return True, picture

    def mostly_damaged(self):
        """Whether most pictures arrived damaged lately.

        That's more than chance, e.g. a bad cable or connection.
        """
        if self.pictures < TROUBLE_FRAMES:
            return False
        mostly = self.damaged * 2 > self.pictures
        self.pictures = self.damaged = 0
        return mostly


def report_damage(camera):
    """Tell the user while most of `camera`'s pictures arrive damaged.

    A picture that arrives whole takes the notice away, so it shows again while
    most don't. The log and a window the user closed hear of it only once.
    """
    if not camera.mostly_damaged():
        return
    problem = _("The camera's pictures arrive damaged.")
    remedy = _("Try another cable or USB port.")
    if not camera.reported:
        camera.reported = True
        report_trouble(problem, remedy)
    elif dialog.is_open():
        dialog.show_notice(trouble_notice(problem, remedy))


def preview(cv2, frame):
    """The part of `frame` tracking looks at, as a JPEG image; None if it fails.

    That's the square in the middle, which the model crops.
    """
    height, width = frame.shape[:2]
    side = min(height, width)
    top, left = (height - side) // 2, (width - side) // 2
    square = frame[top : top + side, left : left + side]
    picture = cv2.resize(square, (PREVIEW_SIZE, PREVIEW_SIZE))
    encoded, jpeg = cv2.imencode(".jpg", picture)
    return jpeg.tobytes() if encoded else None


def is_dark(frame):
    """Whether `frame` is nearly black, as from a covered camera."""
    return bool(frame.mean() < DARK_LEVEL)


def trouble_notice(problem, remedy):
    """What the settings window says about `problem` and its `remedy`.

    With other cameras connected, it also points to them.
    """
    notice = f"{problem} {remedy}"
    if len(cameras()) > 1:
        notice += " " + _("Or pick another camera below.")
    return notice


def report_trouble(problem, remedy):
    """Tell the user in the settings window, opening it if needed, what's wrong."""
    notice = trouble_notice(problem, remedy)
    logger.warning("Head tracking: %s", notice)
    if dialog.is_open() or show_settings():
        dialog.show_notice(notice)


class OneEuroFilter:
    """One-Euro filter for smoothing noisy signals.

    Adaptive: smooth when the signal is still, responsive when it moves.
    """

    def __init__(self, freq=30.0, min_cutoff=1.0, beta=0.007, d_cutoff=1.0):
        """Initialise the filter's cutoff/responsiveness parameters."""
        self.freq = freq
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.x_prev = None
        self.dx_prev = 0.0

    def _alpha(self, cutoff):
        tau = 1.0 / (2.0 * math.pi * cutoff)
        te = 1.0 / self.freq
        return 1.0 / (1.0 + tau / te)

    def __call__(self, x):
        """Filter the next sample `x` and return the smoothed value."""
        if self.x_prev is None:
            self.x_prev = x
            return x

        dx = (x - self.x_prev) * self.freq

        a_d = self._alpha(self.d_cutoff)
        dx_smooth = a_d * dx + (1 - a_d) * self.dx_prev
        self.dx_prev = dx_smooth

        cutoff = self.min_cutoff + self.beta * abs(dx_smooth)

        a = self._alpha(cutoff)
        x_smooth = a * x + (1 - a) * self.x_prev
        self.x_prev = x_smooth

        return x_smooth


def setup(c):
    """Store the core reference, and have tracking's files read ahead meanwhile."""
    global core
    core = c
    if settings_available() and known_cameras():
        threading.Thread(target=warm_up, daemon=True).start()


WARM_UP = """
import os, sys
os.nice(19)
import cv2, sixdrepnet
if sys.argv[1]:
    with open(sys.argv[1], "rb") as model:
        while model.read(1 << 20):
            pass
"""
WARM_UP_TIMEOUT = 300


def warm_up():
    """Read the files tracking needs, so its first start finds them in the cache.

    Reading them from the disk is what makes that start slow. A helper reads
    them at the lowest priority and quits, so EasySpeak stays small; the cache
    gives the memory back when it runs short. Only those who tracked before get
    it, and a library that fails to load is reported when tracking starts.
    """
    try:
        subprocess.run(
            [sys.executable, "-c", WARM_UP, model_file()],
            capture_output=True,
            timeout=WARM_UP_TIMEOUT,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        logger.debug("Head tracking's files weren't read ahead", exc_info=True)


def host_run(cmd):
    """Run a command and capture its output (the plugin's own subprocess seam)."""
    return subprocess.run(cmd, capture_output=True, text=True)


def dbus_call(method, *args):
    """Call GNOME Shell extension for cursor movement."""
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
    return result.returncode == 0


class Desktop:
    """The screens the cursor moves across, as the desktop lays them out.

    `screens` holds `(x, y, width, height)` for each, and the cursor moves with
    the extension's `method`: `MovePointer` over them all, or `MoveTo` on the
    primary screen alone, which counts from that screen's own top left corner.
    The desktop spans the area around all screens, which may have corners on no
    screen, as beside a smaller screen next to a taller.
    """

    def __init__(self, screens, method):
        """Lay out `screens`, moving the cursor over them with `method`."""
        self.screens = screens
        self.method = method
        self.left = min(x for x, _, _, _ in screens)
        self.top = min(y for _, y, _, _ in screens)
        self.width = max(x + w for x, _, w, _ in screens) - self.left
        self.height = max(y + h for _, y, _, h in screens) - self.top

    def nearest(self, x, y, margin=5):
        """The point nearest to `(x, y)` on a screen, `margin` inside its edges."""
        points = [
            (
                max(sx + margin, min(sx + w - margin, x)),
                max(sy + margin, min(sy + h - margin, y)),
            )
            for sx, sy, w, h in self.screens
        ]
        return min(points, key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2)

    def move(self, x, y):
        """Move the cursor to `(x, y)`, or the nearest point on a screen.

        An extension that can't move it over all screens leaves it to the
        primary screen from then on.
        """
        global pointer_spans_screens

        nearest_x, nearest_y = self.nearest(x, y)
        if self.method == "MoveTo":
            left, top, _, _ = self.screens[0]
            moved = dbus_call("MoveTo", int(nearest_x - left), int(nearest_y - top))
        else:
            moved = dbus_call("MovePointer", int(nearest_x), int(nearest_y))
        if moved or self.method == "MoveTo":
            return nearest_x, nearest_y
        logger.warning("The extension can't move the cursor across screens yet")
        pointer_spans_screens = False
        primary = desktop()
        self.__init__(primary.screens, primary.method)
        return self.move(x, y)


def monitors():
    """Each screen's `(x, y, width, height)` on the desktop, or None if unknown.

    The primary screen comes first.

    An extension loaded before `GetMonitors` existed doesn't tell.
    """
    result = host_run(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.Shell",
            "--object-path",
            "/org/easyspeak/Desktop",
            "--method",
            "org.easyspeak.Desktop.GetMonitors",
        ]
    )
    if result.returncode != 0:
        return None
    try:
        screens = json.loads(ast.literal_eval(result.stdout.strip())[0])
        screens.sort(key=lambda s: not s["primary"])
        return [(s["x"], s["y"], s["width"], s["height"]) for s in screens] or None
    except (ValueError, SyntaxError, TypeError, KeyError, IndexError):
        return None


def desktop():
    """All screens as one area, or the primary alone if the extension can't do that."""
    screens = monitors()
    if screens and pointer_spans_screens:
        return Desktop(screens, "MovePointer")
    if screens:
        return Desktop(screens[:1], "MoveTo")
    return Desktop([(0, 0, *get_screen_size())], "MoveTo")


def get_screen_size():
    """Get screen size from GNOME Shell extension."""
    result = host_run(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.Shell",
            "--object-path",
            "/org/easyspeak/Desktop",
            "--method",
            "org.easyspeak.Desktop.GetScreenSize",
        ]
    )

    if result.returncode == 0:
        import re

        match = re.search(r"\((\d+),\s*(\d+)\)", result.stdout)
        if match:
            return int(match.group(1)), int(match.group(2))
    return 1920, 1080


def give_up(reason):
    """End tracking from inside the tracking thread, leaving the reason for the user.

    The thread doesn't speak itself: `start_tracking` waits for it and hands the
    reason to the foreground, which speaks it in order and before listening again.
    """
    global tracking_active, start_failure
    tracking_active = False
    start_failure = reason
    tracking_started.set()


def model_file():
    """The head tracking model the head tracking pack installs, if it's there.

    An empty path has SixDRepNet download the model instead.
    """
    path = MODELS_DIR / "headtrack" / "model.pth"
    return str(path) if path.is_file() else ""


def run_tracking():
    """Main tracking loop.

    While the settings window is open, it only shows what the camera sees, at
    full speed and without the work of tracking, and the cursor stays put. Once
    the window closes, tracking calibrates anew, as the user looks at the screen.
    A camera that stops sending pictures, e.g. unplugged by its privacy shutter,
    is looked up again by its id, as it may come back under another number;
    meanwhile, another connected camera stands in. The window always shows the
    camera in use.
    """
    global tracking_active, stop_event, cursor_x, cursor_y, frozen

    try:
        import cv2
        from sixdrepnet import SixDRepNet
    except ImportError as exc:
        missing = isinstance(exc, ModuleNotFoundError)
        if not missing or exc.name not in ("cv2", "sixdrepnet"):
            logger.exception("The head tracking libraries are installed but broken")
            give_up(_("Sorry, head tracking couldn't start."))
            return
        logger.warning(
            "Head tracking isn't installed (%s). Install EasySpeak with the "
            "head-tracking extra.",
            exc,
        )
        give_up(_("Head tracking isn't installed."))
        return

    try:
        logger.info("Loading SixDRepNet model...")
        model = SixDRepNet(gpu_id=-1, dict_path=model_file())  # CPU mode
    except Exception:
        logger.exception("The head tracking model couldn't be loaded")
        give_up(_("Sorry, head tracking couldn't start."))
        return

    area = desktop()
    area_read = time.monotonic()
    logger.debug("Screens: %s", area.screens)

    index, camera = choose_camera()
    cap = open_camera(cv2, index)

    if not cap.isOpened():
        logger.warning("Cannot open the webcam for head tracking.")
        if cameras():
            give_up(_("I couldn't open the webcam."))
        else:
            give_up(_("I can't find a camera. Connect one, then start tracking again."))
        return
    if camera:
        remember_camera(camera)
        logger.info("Tracking with camera %s (%s)", index, camera)
    tracking_started.set()
    if trail():
        dbus_call("ShowTrail")

    filter_yaw = OneEuroFilter(freq=30.0, min_cutoff=0.8, beta=0.005)
    filter_pitch = OneEuroFilter(freq=30.0, min_cutoff=0.8, beta=0.005)

    # Rolling average buffers for stable output
    BUFFER_SIZE = 15
    yaw_buffer = []
    pitch_buffer = []

    # Velocity tracking for movement gating
    prev_yaw = None
    prev_pitch = None
    VELOCITY_THRESHOLD = 0.3  # Degrees per frame - ignore movement below this

    # Calibration center
    center_yaw = None
    center_pitch = None

    DEAD_ZONE = 3.0  # Degrees - ignore small movements

    # Initialize cursor position
    cursor_x, cursor_y = area.nearest(
        area.left + area.width // 2, area.top + area.height // 2
    )

    logger.info("Head tracking started. Look at center of screen...")
    logger.info("Say 'recalibrate' to reset center, 'stop tracking' to end")

    calibration_frames = 0
    calibration_yaw = 0.0
    calibration_pitch = 0.0
    next_preview = 0.0
    misses = dark = 0
    start_over = False

    while tracking_active and not stop_event.is_set():
        if time.monotonic() - area_read > LAYOUT_REFRESH:
            area, area_read = desktop(), time.monotonic()
        if camera and known_cameras()[:1] != [camera]:
            index, chosen = choose_camera()
            if chosen != camera:
                cap.release()
                cap = open_camera(cv2, index)
                camera = chosen
                start_over = True
                dialog.update(setting_controls())

        ret, frame = cap.read()
        if not ret:
            misses += 1
            if misses % TROUBLE_FRAMES == 0:
                if misses == TROUBLE_FRAMES:
                    report_trouble(
                        _("The camera stopped sending pictures."),
                        _("Check that it's connected."),
                    )
                cap.release()
                index, chosen = choose_camera()
                if chosen is not None:
                    cap = open_camera(cv2, index)
                    if chosen != camera:
                        camera = chosen
                        start_over = True
                        dialog.update(setting_controls())
            time.sleep(0.033)
            continue
        misses = 0
        if frame is None:
            dark = 0
            report_damage(cap)
            continue

        frame = cv2.flip(frame, 1)  # Mirror

        if is_dark(frame):
            dark += 1
            if dark == TROUBLE_FRAMES:
                report_trouble(
                    _("The camera only sees darkness."),
                    _("Open its cover or the laptop lid."),
                )
            continue
        dark = 0

        if dialog.is_open():
            if time.monotonic() >= next_preview:
                next_preview = time.monotonic() + PREVIEW_INTERVAL
                picture = preview(cv2, frame)
                if picture:
                    dialog.show_picture(picture)
            start_over = True
            continue

        if start_over:
            start_over = False
            center_yaw = None
            calibration_frames = 0
            calibration_yaw = calibration_pitch = 0.0
            yaw_buffer.clear()
            pitch_buffer.clear()
            prev_yaw = prev_pitch = None

        pitch, yaw, _roll = model.predict(frame)

        if len(pitch) == 0:
            continue

        raw_pitch = -pitch[0]  # Invert: look up = cursor up
        raw_yaw = -yaw[0]  # Invert: look right = cursor right

        # Auto-calibrate on first 10 frames
        if center_yaw is None:
            calibration_yaw += raw_yaw
            calibration_pitch += raw_pitch
            calibration_frames += 1

            if calibration_frames >= 10:
                center_yaw = calibration_yaw / 10
                center_pitch = calibration_pitch / 10
                logger.info("Calibrated: center=(%.1f, %.1f)", center_yaw, center_pitch)
            continue

        smooth_yaw = filter_yaw(raw_yaw)
        smooth_pitch = filter_pitch(raw_pitch)

        yaw_buffer.append(smooth_yaw)
        pitch_buffer.append(smooth_pitch)
        if len(yaw_buffer) > BUFFER_SIZE:
            yaw_buffer.pop(0)  # pragma: no cover
            pitch_buffer.pop(0)  # pragma: no cover

        avg_yaw = sum(yaw_buffer) / len(yaw_buffer)
        avg_pitch = sum(pitch_buffer) / len(pitch_buffer)

        # Velocity gating - ignore tiny movements (noise)
        if prev_yaw is not None:
            vel_yaw = abs(avg_yaw - prev_yaw)
            vel_pitch = abs(avg_pitch - prev_pitch)

            if vel_yaw < VELOCITY_THRESHOLD and vel_pitch < VELOCITY_THRESHOLD:
                prev_yaw = avg_yaw
                prev_pitch = avg_pitch
                time.sleep(0.033)
                continue

        prev_yaw = avg_yaw
        prev_pitch = avg_pitch

        offset_yaw = avg_yaw - center_yaw
        offset_pitch = avg_pitch - center_pitch

        if abs(offset_yaw) < DEAD_ZONE:
            offset_yaw = 0
        else:
            offset_yaw = (
                offset_yaw - DEAD_ZONE if offset_yaw > 0 else offset_yaw + DEAD_ZONE
            )

        if abs(offset_pitch) < DEAD_ZONE:
            offset_pitch = 0
        else:
            offset_pitch = (
                offset_pitch - DEAD_ZONE
                if offset_pitch > 0
                else offset_pitch + DEAD_ZONE
            )

        # Exponential curve - small moves stay small, accelerates toward edges
        # Preserves sign, applies power curve to magnitude
        EXPO = 2.0  # Higher = more acceleration toward edges
        if offset_yaw != 0:
            sign = 1 if offset_yaw > 0 else -1
            offset_yaw = sign * (abs(offset_yaw) ** EXPO)
        if offset_pitch != 0:
            sign = 1 if offset_pitch > 0 else -1
            offset_pitch = sign * (abs(offset_pitch) ** EXPO)

        gain = speed()
        target_x = area.left + area.width / 2 * (1 + offset_yaw * GAIN_X * gain)
        target_y = area.top + area.height / 2 * (1 + offset_pitch * GAIN_Y * gain)

        # Clamped before dampening, which reads the distance to each edge.
        target_x = max(area.left, min(area.left + area.width - 1, target_x))
        target_y = max(area.top, min(area.top + area.height - 1, target_y))

        # Edge dampening - slow down as we approach edges/corners
        EDGE_MARGIN = 150  # Pixels from edge where dampening kicks in
        MIN_DAMP = 0.3  # Minimum speed at very edge (0.3 = 30% speed)

        dist_left = target_x - area.left
        dist_right = area.left + area.width - 1 - target_x
        dist_top = target_y - area.top
        dist_bottom = area.top + area.height - 1 - target_y

        closest_x = min(dist_left, dist_right)
        closest_y = min(dist_top, dist_bottom)

        damp_x = (
            1.0
            if closest_x > EDGE_MARGIN
            else MIN_DAMP + (1.0 - MIN_DAMP) * (closest_x / EDGE_MARGIN)
        )
        damp_y = (
            1.0
            if closest_y > EDGE_MARGIN
            else MIN_DAMP + (1.0 - MIN_DAMP) * (closest_y / EDGE_MARGIN)
        )

        damp = min(damp_x, damp_y)  # Use tightest dampening for corners

        if not frozen:
            target_x_damped = cursor_x + (target_x - cursor_x) * damp
            target_y_damped = cursor_y + (target_y - cursor_y) * damp

            cursor_x = target_x_damped
            cursor_y = target_y_damped

            cursor_x, cursor_y = area.move(cursor_x, cursor_y)

        time.sleep(0.033)  # ~30fps

    cap.release()
    dbus_call("HideTrail")
    tracking_active = False
    logger.info("Tracking stopped.")


def start_tracking():
    """Start the head-tracking thread; returns (started, message).

    Waits until the thread runs or gives up, at most `STARTUP_TIMEOUT` seconds, so
    the message tells the truth: "Tracking", or why tracking couldn't start. A thread
    from an earlier attempt that is still busy, e.g. still loading the model after a
    timeout, must finish first: started anew, it would report into this attempt.
    """
    global tracking_active, tracking_thread, stop_event, frozen, start_failure
    global pointer_spans_screens

    if tracking_active:
        return False, _("Already tracking")
    if tracking_thread is not None:
        tracking_thread.join(timeout=1.0)
        if tracking_thread.is_alive():
            return False, _("Head tracking is still busy. Try again in a moment.")

    stop_preview()
    frozen = False
    stop_event.clear()
    pointer_spans_screens = True
    tracking_started.clear()
    start_failure = None
    tracking_active = True
    tracking_thread = threading.Thread(target=run_tracking, daemon=True)
    tracking_thread.start()
    if not tracking_started.wait(STARTUP_TIMEOUT):
        logger.warning("Head tracking didn't start within %s seconds.", STARTUP_TIMEOUT)
        stop_event.set()
        tracking_active = False
        return False, _("Sorry, head tracking couldn't start.")
    if start_failure:
        return False, start_failure
    return True, _("Tracking")


def cleanup():
    """Stop tracking on interpreter exit, e.g. after Ctrl+C, so no trail is left.

    The tracking thread would hide the trail itself, but it ends with the
    interpreter without getting the chance.
    """
    if tracking_active:
        stop_event.set()
        dbus_call("HideTrail")


atexit.register(cleanup)


def stop_tracking():
    """Signal the tracking thread to stop; returns (stopped, message)."""
    global tracking_active, stop_event
    stop_event.set()
    tracking_active = False
    dialog.close()
    time.sleep(0.2)
    return True, _("Stopped")


def recalibrate():
    """Reset calibration - will auto-calibrate on next frames.

    Restarts tracking, so a restart that fails, e.g. because the webcam is gone,
    ends tracking and returns the reason instead of "Recalibrating".
    """
    # center_yaw/pitch are in the tracking thread scope, so restart tracking
    if tracking_active:
        stop_tracking()
        time.sleep(0.3)
        started, msg = start_tracking()
        if not started:
            return False, msg
        return True, _("Recalibrating")
    return False, _("Not tracking")


# "Head tracking" as the speech model writes it, "hat tracking" among others.
HEAD_TRACKING = re.compile(r"\b(?:head|heads|hat|had)\s+tracking\b")


def spoken_command(text):
    """`text` in lower case, with "head tracking" said as "tracking"."""
    return HEAD_TRACKING.sub("tracking", text.lower())


def handle(cmd, core):
    """Start/stop tracking or run a tracking command; None if not head-tracking.

    Saying just "head tracking" starts it too.
    """
    global cursor_x, cursor_y
    cmd_lower = spoken_command(cmd)

    # Start tracking
    if cmd_lower.strip(" .!?") == "tracking" or any(
        w in cmd_lower for w in ["start tracking", "begin tracking", "enable tracking"]
    ):
        if not tracking_active:
            dbus_call(
                "ShowMessage", "camera-web-symbolic", _("Starting head tracking…")
            )
            core.speak(_("Starting head tracking."))
        first_time_here = not tracking_active and new_setup()
        try:
            success, msg = start_tracking()
            core.speak(msg)
            shown = (
                success
                and (first_time_here or always_show() or dialog.is_open())
                and show_settings()
            )
        finally:
            dbus_call("HideMessage")
        if success:
            if shown and first_time_here:
                core.speak(_("The settings window shows the camera and speed."))
            listen_for_tracking_commands(core)
        return True

    # Stop tracking
    if any(
        w in cmd_lower
        for w in [
            "stop tracking",
            "end tracking",
            "close tracking",
            "quit tracking",
            "disable tracking",
            "tracking off",
            "stop track",
        ]
    ):
        success, msg = stop_tracking()
        core.speak(msg)
        return True

    if tracking_active and not in_tracking_mode:
        listen_for_tracking_commands(core, cmd)
        return True

    # Recalibrate
    if "recalibrate" in cmd_lower or "calibrate" in cmd_lower:
        success, msg = recalibrate()
        core.speak(msg)
        return True

    return None


def listen_for_tracking_commands(core, first=None):
    """Run the tracking mode, opened once however the other plugins pass it on."""
    global in_tracking_mode

    in_tracking_mode = True
    try:
        track_commands(core, first)
    finally:
        in_tracking_mode = False


def track_commands(core, first):
    """Handle tracking commands until tracking stops or the mode ends.

    What isn't a tracking command goes on to the other plugins, e.g. for a
    bigger cursor, with the cursor held still meanwhile, as another plugin's
    mode, like the grid, may take over for a while.
    Core owns the listening loop (see
    [`listen_modal`][core.main.EasySpeak.listen_modal]) so the tray keeps working while
    tracking holds the microphone. The mode also ends as soon as tracking stops
    otherwise, e.g. with the settings window's Cancel button or a webcam that
    failed to open, so the user isn't left in a mode with nothing driving the
    cursor.

    Left after a while without commands, the mode opens again with `first`, a
    command said after the wake word while the head still steers the cursor.
    """
    global tracking_active, cursor_x, cursor_y, frozen

    area = desktop()

    logger.info("Tracking mode: freeze, nudge, click, or stop tracking")

    commands = core.listen_modal(
        "tracking",
        prompt=(
            "click double click right click freeze go nudge up down left "
            "right recalibrate faster slower next camera tracking settings "
            "always show don't always show show trail hide trail "
            "start tracking done stop tracking head tracking close cancel"
        ),
        timeout=10,
        idle_timeout=30,
        should_continue=lambda: tracking_active,
    )
    for spoken in itertools.chain([first] if first else [], commands):
        cmd_lower = spoken_command(spoken)
        if not tracking_active:
            break

        logger.debug("  ← %s", cmd_lower)

        words = cmd_lower.split()
        said = cmd_lower.strip(" .!?")
        closing = (
            said in ("close", "hide", "done")
            or "start tracking" in said
            or (words[:1] in (["close"], ["hide"]) and "settings" in words)
        )
        if closing and dialog.close():
            core.speak(_("Settings closed. The cursor follows your head."))
            continue
        if closing and said != "done":
            if "settings" in words:
                core.speak(_("The settings window isn't open."))
            continue

        # Exit commands
        if any(
            w in cmd_lower
            for w in [
                "stop tracking",
                "end tracking",
                "close tracking",
                "stop",
                "cancel",
                "escape",
                "exit",
                "quit",
                "done",
            ]
        ):
            frozen = False
            stop_tracking()
            core.speak(_("Stopped"))
            return

        if {"trail", "trails"} & set(said.split()):
            hidden = {"hide", "no", "off", "don't", "dont", "without"} & set(words)
            core.speak(set_trail(not hidden))
            dialog.update(setting_controls())
            continue
        if "always show" in cmd_lower:
            negated = {"don't", "dont", "not", "never"} & set(words)
            core.speak(set_always_show(not negated))
            dialog.update(setting_controls())
            continue
        if "tracking settings" in cmd_lower:
            if show_settings():
                core.speak(_("Here are the settings."))
            else:
                core.speak(_("Sorry, the settings window couldn't open."))
            continue

        if "next camera" in cmd_lower:
            core.speak(switch_camera())
            dialog.update(setting_controls())
            continue
        if len(words) == 2 and words[0] == "camera" and spoken_number(words[1]):
            core.speak(switch_camera(spoken_number(words[1])))
            dialog.update(setting_controls())
            continue

        if "faster" in words or "slower" in words:
            step = BIG_SPEED_STEP if "much" in words else SPEED_STEP
            core.speak(change_speed(step if "faster" in words else 1 / step))
            dialog.update(setting_controls())
            continue

        # Freeze/Go
        if any(w in cmd_lower for w in ["freeze", "free", "rees", "frees"]):
            frozen = True
            # "Frozen" contains none of the words that trigger this branch, so
            # hearing itself back can't freeze again.
            core.speak(_("Frozen"))
            logger.debug("  → Frozen at (%d, %d)", int(cursor_x), int(cursor_y))
            continue

        if cmd_lower in ["go", "go go", "unfreeze", "resume", "track"]:
            frozen = False
            core.speak(_("Following"))
            logger.debug("  → Resumed")
            continue

        # Frozen, a direction alone nudges; following the head, a nudge freezes.
        bare = re.findall(r"[\w']+", cmd_lower)
        nudging = bool({"nudge", "notch", "move"} & set(bare))
        if (frozen or nudging) and any(
            w in cmd_lower for w in ["nudge", "move", "up", "down", "left", "right"]
        ):
            if not frozen:
                frozen = True
                core.speak(_("Frozen"))
            if any(w in cmd_lower for w in ["up", "north"]):
                cursor_y -= NUDGE_AMOUNT
            if any(w in cmd_lower for w in ["down", "south"]):
                cursor_y += NUDGE_AMOUNT
            if any(w in cmd_lower for w in ["left", "west"]):
                cursor_x -= NUDGE_AMOUNT
            if any(w in cmd_lower for w in ["right", "east", "write"]):
                cursor_x += NUDGE_AMOUNT
            cursor_x, cursor_y = area.move(cursor_x, cursor_y)
            continue

        # Recalibrate
        if "recalibrate" in cmd_lower or "calibrate" in cmd_lower:
            frozen = False
            recalibrated, msg = recalibrate()
            core.speak(msg)
            if not recalibrated:
                return
            continue

        # Click commands
        if "double" in cmd_lower:
            dbus_call("DoubleClick", int(cursor_x), int(cursor_y))
            continue

        if bare == ["right", "like"] or any(
            w in cmd_lower for w in ["right click", "right-click", "write click"]
        ):
            dbus_call("RightClick", int(cursor_x), int(cursor_y))
            continue

        if bare == ["like"] or any(
            w in cmd_lower
            for w in ["click", "select", "press", "kick", "quick", "flick"]
        ):
            dbus_call("Click", int(cursor_x), int(cursor_y))
            continue

        if said == "tracking":
            continue
        held, frozen = frozen, True
        try:
            carry_on = core.route_command(spoken, skip=NAME)
        finally:
            frozen = held
        if not carry_on or core.exit_requested:
            stop_tracking()
            return

    if not tracking_active:
        logger.info("Tracking stopped; leaving tracking mode")
        core.speak(_("Stopped"))
