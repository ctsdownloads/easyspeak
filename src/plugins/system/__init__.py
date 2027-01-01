"""System Plugin - Volume, brightness, do not disturb, cursor size."""

import atexit
import os

from easyspeak.core.i18n import translator
from easyspeak.core.vocabulary import Vocabulary

_ = translator(__file__)
vocab = Vocabulary(__file__)

NAME = "system"
LABEL = _("System controls")
DESCRIPTION = "System controls"

UP_DOWN = f"{vocab.say('up', limit=1)}/{vocab.say('down', limit=1)}"
ON_OFF = f"{vocab.say('on', limit=1)}/{vocab.say('off', limit=1)}"

COMMANDS = [
    f"{vocab.say('volume', limit=1)} {UP_DOWN} - " + _("adjust volume"),
    f"{vocab.say('mute', limit=1)} - " + _("toggle mute"),
    f"{vocab.say('brightness', limit=1)} {UP_DOWN} - " + _("adjust screen brightness"),
    f"{vocab.say('dnd', limit=1)} {ON_OFF} - " + _("toggle notifications"),
    f"{vocab.say('bigger', limit=1)}/{vocab.say('smaller', limit=1)}/"
    f"{vocab.say('normal', limit=1)} {vocab.say('cursor', limit=1)} - "
    + _("change the cursor size"),
]

core = None


KEY_MUTE = 113
KEY_VOLUME_DOWN = 114
KEY_VOLUME_UP = 115
KEY_BRIGHTNESS_DOWN = 224
KEY_BRIGHTNESS_UP = 225

# gdbus invocation for org.gnome.SettingsDaemon.Power.Screen, minus the method name.
_POWER_SCREEN = [
    "gdbus",
    "call",
    "--session",
    "--dest",
    "org.gnome.SettingsDaemon.Power",
    "--object-path",
    "/org/gnome/SettingsDaemon/Power",
    "--method",
]


def setup(c):
    """Store the core reference for use by the plugin's handlers."""
    global core
    core = c


def _media_key(core, keycode, fallback):
    """Replay a multimedia key for the desktop's native OSD (and chime for volume).

    Falls back to the given command if key injection is unavailable (e.g. a non-GNOME
    session); the setting still changes, just without the feedback.
    """
    if not core.tap_key(keycode):
        core.host_run(fallback)


def volume_up(core):
    """Raise the volume one step."""
    _media_key(
        core, KEY_VOLUME_UP, ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%+"]
    )


def volume_down(core):
    """Lower the volume one step."""
    _media_key(
        core, KEY_VOLUME_DOWN, ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"]
    )


def volume_mute(core):
    """Toggle mute on the default audio sink."""
    _media_key(core, KEY_MUTE, ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])


def volume_max(core):
    """Jump near the top (85%, not a blast); no media key does this."""
    core.host_run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "85%"])


def volume_min(core):
    """Drop low (15%, still audible, not a mute), set directly like volume_max."""
    core.host_run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "15%"])


def brightness_up(core):
    """Raise screen brightness one step."""
    _media_key(
        core,
        KEY_BRIGHTNESS_UP,
        [*_POWER_SCREEN, "org.gnome.SettingsDaemon.Power.Screen.StepUp"],
    )


def brightness_down(core):
    """Lower screen brightness one step."""
    _media_key(
        core,
        KEY_BRIGHTNESS_DOWN,
        [*_POWER_SCREEN, "org.gnome.SettingsDaemon.Power.Screen.StepDown"],
    )


def dnd_on(core):
    """Enable do-not-disturb by hiding notification banners."""
    core.host_run(
        ["gsettings", "set", "org.gnome.desktop.notifications", "show-banners", "false"]
    )


def dnd_off(core):
    """Disable do-not-disturb by showing notification banners again."""
    core.host_run(
        ["gsettings", "set", "org.gnome.desktop.notifications", "show-banners", "true"]
    )


# The cursor sizes the desktop's accessibility settings offer, the normal one first.
CURSOR_SIZES = [24, 32, 48, 64, 96]
MEDIUM_CURSOR_SIZE = 48

# The size before EasySpeak first changed it, and the size it set last.
cursor_before = None
cursor_set = None


def cursor_setting():
    """The `gsettings` schema and key of the cursor size, Cinnamon's or GNOME's."""
    if "cinnamon" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower():
        return ["org.cinnamon.desktop.interface", "cursor-size"]
    return ["org.gnome.desktop.interface", "cursor-size"]


def cursor_size(core):
    """The cursor size now in effect, or the normal one if it can't be read."""
    result = core.host_run(["gsettings", "get", *cursor_setting()])
    try:
        return int(result.stdout.strip())
    except (AttributeError, TypeError, ValueError):
        return CURSOR_SIZES[0]


def change_cursor_size(core, change):
    """Change the cursor size as `change` says, the word for it in the vocabulary.

    "bigger" and "smaller" go one size up or down, "largest", "smallest" and
    "medium" straight there, and "normal" back to the normal size. The reply
    names no size word, so hearing it back changes nothing.
    """
    now = cursor_size(core)
    bigger = [size for size in CURSOR_SIZES if size > now]
    smaller = [size for size in CURSOR_SIZES if size < now]
    new = {
        "bigger": bigger[:1],
        "largest": bigger[-1:],
        "smaller": smaller[-1:],
        "smallest": smaller[:1],
        "medium": [MEDIUM_CURSOR_SIZE] if now != MEDIUM_CURSOR_SIZE else [],
        "normal": CURSOR_SIZES[:1],
    }[change]
    if not new:
        if change in ("bigger", "largest"):
            core.speak(_("That's the largest size."))
        elif change in ("smaller", "smallest"):
            core.speak(_("That's the smallest size."))
        else:
            core.speak(_("The cursor is that size already."))
        return
    global cursor_before, cursor_set
    core.host_run(["gsettings", "set", *cursor_setting(), str(new[0])])
    if cursor_before is None:
        cursor_before = now
    cursor_set = new[0]
    if change == "normal":
        core.speak(_("Cursor size restored."))
    elif new[0] > now:
        core.speak(_("Cursor enlarged."))
    else:
        core.speak(_("Cursor reduced."))


def restore_cursor_size():
    """Put the cursor back to its size before EasySpeak changed it, on exit.

    A size picked since by other means, e.g. in the desktop's settings, stays.
    """
    if cursor_set is None or core is None:
        return
    if cursor_size(core) == cursor_set and cursor_set != cursor_before:
        core.host_run(["gsettings", "set", *cursor_setting(), str(cursor_before)])


atexit.register(restore_cursor_size)


def handle(cmd, core):
    """Route a volume/brightness/DND command; return None if none matched.

    Every word comes from the vocabulary table and is matched whole, so "silent"
    doesn't fire on "silently", "softer" on "softest", and "screenshot" isn't read
    as a screen command.
    """
    says = lambda key: vocab.says(cmd, key)  # noqa: E731

    # Volume: "louder"/"quieter" etc. work on their own, without "volume"/"sound".
    if says("very"):
        if says("loud"):
            volume_max(core)
            return True
        if says("quiet"):
            volume_min(core)
            return True
    louder, quieter = says("louder"), says("quieter")
    # No spoken feedback for volume/mute: GNOME's native OSD and chime already
    # acknowledge the change (and a spoken reply would be inaudible once muted).
    if says("volume") or louder or quieter:
        if says("up") or louder:
            volume_up(core)
            return True
        if says("down") or quieter:
            volume_down(core)
            return True
        if says("mute"):
            volume_mute(core)
            return True

    if says("mute"):
        volume_mute(core)
        return True

    if says("brightness"):
        if says("up") or says("brighter"):
            core.speak(_("Brighter."))
            brightness_up(core)
            return True
        if says("down") or says("dimmer"):
            core.speak(_("Dimmer."))
            brightness_down(core)
            return True

    dnd_named = says("dnd")
    if dnd_named or says("notifications"):
        turning_on, turning_off = says("on"), says("off")
        if not (turning_on or turning_off):
            return None  # a bare "notifications" says nothing about direction
        # Silencing notifications is do-not-disturb ON, so the notifications
        # vocabulary maps the other way round.
        if turning_on if dnd_named else turning_off:
            core.speak(_("Do not disturb on."))
            dnd_on(core)
        else:
            core.speak(_("Do not disturb off."))
            dnd_off(core)
        return True

    if says("cursor"):
        for change in ("largest", "smallest", "medium", "bigger", "smaller", "normal"):
            if says(change):
                change_cursor_size(core, change)
                return True

    return None  # Not handled
