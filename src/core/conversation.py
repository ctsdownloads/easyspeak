"""Small talk: the words people say in passing, which aren't commands.

"Yeah.", "Okay, thanks." or a hesitant "um" are what people say to someone who
listens. This module recognizes them, in the active language and in English,
so EasySpeak can answer thanks, a greeting or "how are you" in kind and let the
rest pass in silence, instead of answering "I didn't understand". It also takes
a command out of the small talk around it, as in "okay, scroll down". It only
compares words with the core's `[conversation]` vocabulary, which costs next to
nothing, so anything slower, such as a language model, can come after it.

- `hesitation`: sounds people make while thinking, "um", "uh", "äh". They mean
  nothing anywhere, so `without_hesitations` can take them out of dictated text.
- `acknowledgement`: words that answer or agree, "yeah", "okay", "i see".
- `courtesy`: "please", "you're welcome".
- `yes` and `no`: answers to a question EasySpeak asks, "sure", "no thanks".
- `thanks`, `wellbeing` and the greetings `greeting`, `morning`, `afternoon`
  and `evening`: "thank you", "how are you", "hello", "good morning", which get
  a reply, one of several, so the same words don't come every time.

All but hesitations are small talk on their own or around a command, but real
words in a sentence. EasySpeak's replies are small talk, too, so the microphone
hearing one back doesn't start a conversation with itself.
"""

import random
import re
import time
from functools import cache

from .i18n import _
from .vocabulary import Vocabulary

# Small talk that gets a reply, the first kind said answered, with one of its
# replies. A greeting that names the time of day gets the same one back.
REPLIES = {
    "wellbeing": (
        _("I'm fine, thanks."),
        _("I'm good, thanks."),
        _("Very well, thank you."),
    ),
    "morning": (_("Good morning!"),),
    "afternoon": (_("Good afternoon!"),),
    "evening": (_("Good evening!"),),
    "greeting": (_("Hello!"), _("Hi there!")),
    "thanks": (
        _("You're welcome."),
        _("Anytime."),
        _("Happy to."),
        _("My pleasure."),
    ),
}
# The reply last given to each kind of small talk, so it isn't the next one.
last_replies: dict[str, str] = {}
KINDS = ("hesitation", "acknowledgement", "courtesy", "yes", "no", *REPLIES)
# What may stand between the words of small talk: spaces and punctuation, but
# not the dot inside a name such as "example.cool".
GAP = r"(?:[\s,!?;:…¡¿«»\"“”„]|\.(?!\w))+"


@cache
def vocabulary():
    """The core's vocabulary, whose `[conversation]` section lists the words."""
    return Vocabulary(__file__)


def phrases(*kinds):
    """Return the phrases of `kinds`, longest first: "thank you" before "thank".

    Hesitations count in the active language only, and not at all for a language
    without a table of its own: English ones such as "er" and "um" are real words
    in German and Portuguese.
    """
    vocab = vocabulary()
    has_own = vocab.language == "en" or len(vocab.tables) > 1
    own_table = vocab.tables[:1] if has_own else []
    return sorted(
        {
            phrase
            for kind in kinds
            for table in (own_table if kind == "hesitation" else vocab.tables)
            for phrase in table.get("conversation", {}).get(kind, [])
        },
        key=len,
        reverse=True,
    )


@cache
def pattern(*kinds):
    """A regex for one phrase of `kinds` as whole words, spaces being gaps.

    Without any phrase, it matches nothing at all.
    """
    words = "|".join(
        GAP.join(re.escape(word) for word in phrase.split())
        for phrase in phrases(*kinds)
    )
    if not words:
        return "(?!)"
    return rf"(?<![\w'-])(?:{words})(?![\w'-])"


def mentions(text, kind):
    """Whether `text` holds a phrase of `kind`, spelled as small talk is matched."""
    return re.search(pattern(kind), normalize(text), re.IGNORECASE) is not None


@cache
def edges():
    """Regexes for one phrase of small talk at the start and at the end of text.

    One phrase each, taken off one after the other: a regex repeating phrases
    that overlap, as "danke schön" and "schön" do, would take ever longer to
    give up on a long command.
    """
    talk = pattern(*KINDS)
    return (
        re.compile(rf"^(?:{GAP})?{talk}(?:{GAP}|$)", re.IGNORECASE),
        re.compile(rf"(?:^|{GAP}){talk}(?:{GAP})?$", re.IGNORECASE),
    )


def normalize(text):
    """Return `text` with its typographic apostrophes (U+2019) made plain."""
    return text.replace("\u2019", "'")


def trim_start(text):
    """Return `text` without the small talk before it.

    "Okay, search for thank you" becomes "search for thank you", keeping what
    may be part of a command at its end.
    """
    start = edges()[0]
    text = normalize(text)
    while match := start.search(text):
        text = text[match.end() :]
    return text.strip()


def trim(text):
    """Return `text` without the small talk before and after it.

    "Okay, scroll down, thanks" becomes "scroll down", and "yeah, thanks"
    becomes "". What stands in the middle stays, as it's part of what was said.
    """
    end = edges()[1]
    text = trim_start(text)
    while match := end.search(text):
        text = text[: match.start()]
    return text.strip()


def commands_in(text):
    """Return what may be the command in `text` wrapped in small talk.

    First without the small talk before it, as the end of "okay, search for
    thank you" belongs to the command, then without it on both sides, as in
    "okay, scroll down, thanks". Nothing when `text` has no small talk around
    it, or is nothing but small talk.
    """
    return [
        command
        for command in dict.fromkeys((trim_start(text), trim(text)))
        if command and command != text.strip()
    ]


def is_small_talk(text):
    """Whether `text` is nothing but small talk, such as "yeah, okay"."""
    return bool(text.strip()) and not trim(text)


def time_of_day(hour):
    """The greeting that fits `hour`, `morning` to `evening`, or None at night."""
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 18:
        return "afternoon"
    if 18 <= hour < 23:
        return "evening"
    return None


def reply(text, hour=None):
    """Return what to answer to `text`, or None when it needs no answer.

    Only small talk gets a reply, and only thanks, a greeting or "how are you";
    "yeah" or "okay" say that someone listens, which needs no answer. The reply
    is any of its kind's but the one given last time, and a plain "hello" may
    also get the greeting for the time of day at `hour`, now by default.
    """
    if not is_small_talk(text):
        return None
    kind = next((kind for kind in REPLIES if mentions(text, kind)), None)
    if kind is None:
        return None
    answers = REPLIES[kind]
    if kind == "greeting":
        daytime = time_of_day(time.localtime().tm_hour if hour is None else hour)
        answers += REPLIES.get(daytime, ())
    fresh = [answer for answer in answers if answer != last_replies.get(kind)]
    last_replies[kind] = answer = random.choice(fresh or answers)  # noqa: S311
    return answer


def answer(text):
    """Whether `text` answers a question with yes (True) or no (False), or None.

    "Yes, please" is a yes and "no, thanks" a no. Anything but small talk, or
    small talk saying both or neither, as "thanks" does, is no answer.
    """
    if not is_small_talk(text):
        return None
    yes, no = mentions(text, "yes"), mentions(text, "no")
    return yes if yes != no else None


@cache
def hesitations():
    """A regex for a hesitation sound and the comma and spaces after it."""
    return re.compile(rf"{pattern('hesitation')}[,\s]*", re.IGNORECASE)


def without_hesitations(text):
    """Return `text` without hesitation sounds, with the comma after one.

    "So, um, I think" becomes "So, I think", and "Uh, the plan" becomes "The
    plan". Words that answer or agree stay, as in a sentence they mean what they
    say.
    """
    kept = hesitations().sub("", text)
    kept = re.sub(r"[\s,]+([,.!?;:…])", r"\1", kept)
    kept = re.sub(r"\s{2,}", " ", kept).strip()
    if kept and kept != text.strip() and text.lstrip()[:1].isupper():
        kept = kept[0].upper() + kept[1:]
    return kept
