# Writing plugins

Drop a Python file in `plugins/` and it gets loaded automatically. A plugin that
speaks in the user's language is a package instead: a directory with an
`__init__.py` holding the same code, plus a `locale/` directory of translations
(see [Translations](#translations)).

```python
NAME = "myplugin"
LABEL = "My plugin"
DESCRIPTION = "What it does"

COMMANDS = [
    "say hello - speaks a greeting",
]


def setup(core):
    """Called once at startup. Store the core reference if needed."""


def handle(cmd, core):
    """Called for every voice command.

    Return True if handled, None to pass to the next plugin.
    """
    if "say hello" in cmd:
        core.speak("Hello there!")
        return True
    return None
```

## The plugin contract

A module is loaded as a plugin if it exposes a `NAME` and a `handle` function.
There is no base class to subclass — plugins follow a duck-typed protocol:

```mermaid
classDiagram
    class PluginContract {
        <<protocol>>
        +str NAME
        +str LABEL
        +str DESCRIPTION
        +int PRIORITY
        +list COMMANDS
        +translator _
        +Vocabulary vocab
        +setup(core)
        +handle(cmd, core)
    }
    PluginContract <|.. base
    PluginContract <|.. apps
    PluginContract <|.. browser
    PluginContract <|.. dictation
    PluginContract <|.. mousegrid
    style base stroke:var(--md-mermaid-node-fg-color),stroke-dasharray:5
    style apps stroke:var(--md-mermaid-node-fg-color),stroke-dasharray:5
    style browser stroke:var(--md-mermaid-node-fg-color),stroke-dasharray:5
    style dictation stroke:var(--md-mermaid-node-fg-color),stroke-dasharray:5
    style mousegrid stroke:var(--md-mermaid-node-fg-color),stroke-dasharray:5
```

The dashed boxes are examples of bundled plugins that implement the contract;
yours joins them the same way.

- `NAME` — short identifier shown in the help screen (required)
- `LABEL` — optional; the plugin's name for people, e.g. "Mouse grid". Started
  with `-v`, EasySpeak titles the notification of each warning or error the
  plugin logs with it and says it aloud, so the user knows which feature is
  affected; without it, the plugin's messages carry EasySpeak's own name
- `DESCRIPTION` — one-line summary for the help screen
- `COMMANDS` — list of `"phrase - description"` strings for the help screen
- `_` — optional; a localized package's translator, `translator(__file__)`,
  wrapped around everything it speaks (see [Translations](#translations))
- `vocab` — optional; a localized package's vocabulary, `Vocabulary(__file__)`,
  the words it listens for, read from its `locale/<language>/vocabulary.toml`
- `setup(core)` — optional one-time hook; store the `core` reference and do any
  host-environment setup here
- `handle(cmd, core)` — required; returns `True` if it consumed the command,
  `False` to make the daemon exit, or `None` to pass the command on
- `handle_unclaimed(cmd, core)` — optional second pass, returning the same; it
  gets what no plugin's `handle` took, small talk included, for what the plugin
  may mean although it isn't one of its commands, as the grid opens for "show
  me the grit", a misheard "grid", once no other plugin took it

A plain module has neither `_` nor `vocab`: it speaks English and matches the
words in its code. A localized package binds `_` for what it says, and `vocab`
as well if it listens for words of its own; the browser and grid modes, for
example, have the first but not the second.

## Core methods you can use

| Method | Purpose |
|--------|---------|
| `core.speak("text")` | Text-to-speech response |
| `core.host_run(["cmd", "arg"])` | Run a shell command |
| `core.transcribe(audio)` | Transcribe audio to text |
| `core.wait_for_speech()` | Wait for the user to start speaking |
| `core.record_until_silence()` | Record until the user stops |
| `core.deactivate()` | Put the assistant to sleep |
| `core.ask("question", on_yes, on_no)` | Ask a yes/no question; the answer calls `on_yes()` or `on_no()` |

The full surface is documented on the [`EasySpeak`][core.main.EasySpeak]
class.

## Settings

A plugin that remembers the user's choices keeps them in its own section of
the shared settings file, `~/.config/easyspeak/easyspeak.conf`:

```python
from easyspeak.core.settings import Settings

settings = Settings(NAME)
speed = settings.get_float("speed", 1.0)
settings.set("speed", speed * 1.25)
```

A change is written at once, and one made by another program, such as a
settings dialog, is seen on the next lookup. See
[`core.settings`][core.settings].

## Routing order

A command is offered to the plugins in order of their `PRIORITY` (default 50,
lower first, equal ones by name). The grid and head-tracking modes declare `0`
and `1`, so their words reach them before a look-alike elsewhere, and the base
plugin declares `100` to act as the catch-all for help and exit. Files and
directories whose names start with `_` are skipped.

## Translations

A plugin has two kinds of language-specific text, kept in two kinds of file
under its `locale/<language>/` directory:

- **What it says** — the spoken replies — is a gettext catalog,
  `LC_MESSAGES/<plugin>.po`: one English string, one translation, the tooling
  translators know.
- **What it listens for** — phrases with several ways of saying each,
  mishearings included, mapped to an action — is a `vocabulary.toml` table.
  That is recognition data tuned by testing, not a translation, so it is data
  the plugin reads rather than strings in its code. The dictation plugin's
  table is the model: its exit phrases, key names, counts and spoken
  punctuation live there, one file per language, English included.

Replies are written in English and spoken in the user's language where a
translation exists. A plugin opts in with one line and wraps what it speaks:

```python
from easyspeak.core.i18n import translator

_ = translator(__file__)

LABEL = _("My plugin")


def handle(cmd, core):
    if "say hello" in cmd:
        core.speak(_("Hello there!"))
        return True
    return None
```

The `LABEL` is translated the same way, as EasySpeak says it, too. Text with a
value in it stays a template until it is looked up:
`core.speak(_("Opening {app}.").format(app=app))`.

What the plugin listens for goes the same way, through its `vocabulary.toml`:

```toml
[commands]
hello = ["say hello", "greet me"]
```

```python
from easyspeak.core.vocabulary import Vocabulary

vocab = Vocabulary(__file__)


def handle(cmd, core):
    if vocab.says(cmd, "hello"):
        core.speak(_("Hello there!"))
        return True
    return None
```

`says` matches any of the key's phrases as whole words, in the active language's
table and in the English one, so the English phrases keep working whatever the
language; `which(cmd, section)` names the key of a section that was said, for
things like app or folder names; `say(key)` gives the first ways of saying it in
the active language, for a help line: `f"{vocab.say('hello')} - " + _("greet")`
lists the German words when German is active and the English ones otherwise. Commands are transcribed in the active language
once the core has a table for it (German, Italian, French and Spanish have one),
so list the words people actually say, mishearings included.

Small talk needs no handling: what a plugin doesn't take goes to the core, which
briefly answers thanks, a greeting or "how are you", lets "yeah" or "okay" pass
in silence, and gives a command wrapped in small talk, as in "okay, scroll
down", a second try without it. So a plugin matches its commands as usual, and
its own words come before the small talk. A plugin that reads what people say
for itself, as dictation does, can use the core's helpers:
`is_small_talk(text)`, `trim(text)` for the command inside, and
`without_hesitations(text)`, which takes "um" and "äh" out of a sentence and
keeps every word that means something. See
[`core.conversation`][core.conversation].

The translations are gettext catalogs beside the code, one per language:
`myplugin/locale/de/LC_MESSAGES/myplugin.po`, the domain being the package's
name. `just translations de` extracts the wrapped strings and creates or
refreshes every `.po` for German; then fill in the `msgstr` lines, in Poedit or
any editor. A string without a translation is spoken in English, and
`just check-translations` (run in CI) fails while a catalog lags behind the
code. See [`core.i18n`][core.i18n].

See the [Plugins API reference](reference/plugins.md) for the generated
documentation of every bundled plugin.
