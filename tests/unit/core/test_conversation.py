"""Tests for small talk recognition."""

from pathlib import Path

import polib
import pytest
from easyspeak.core import conversation
from easyspeak.core.vocabulary import Vocabulary

BASE_PLUGIN = (
    Path(conversation.__file__).parents[1] / "plugins" / "base" / "__init__.py"
)


@pytest.fixture(autouse=True)
def replies_in_turn(first_replies):
    """Every test here picks replies in turn."""


@pytest.fixture
def german(monkeypatch):
    """Recognize small talk as with German as the active language."""
    caches = (conversation.pattern, conversation.edges, conversation.hesitations)
    for cached in caches:
        cached.cache_clear()
    monkeypatch.setattr(
        conversation, "vocabulary", lambda: Vocabulary(conversation.__file__, "de")
    )
    yield
    for cached in caches:
        cached.cache_clear()


@pytest.mark.parametrize(
    "said",
    [
        "Yeah.",
        "okay, thanks",
        "Mm-hmm.",
        "i see",
        "thank you very much",
        "um",
        "Yes, yes, yes.",
    ],
)
def test_words_said_in_passing_are_small_talk(said):
    assert conversation.is_small_talk(said)


@pytest.mark.parametrize(
    "said",
    ["", "  ", "scroll down", "okay, scroll down", "okay-ish", "seeing is believing"],
)
def test_anything_else_is_no_small_talk(said):
    assert not conversation.is_small_talk(said)


@pytest.mark.parametrize(
    ("said", "command"),
    [
        ("okay, scroll down, thanks", "scroll down"),
        ("um open firefox please", "open firefox"),
        ("Yeah, so, er, open documents.", "so, er, open documents."),
        ("right click", "right click"),
        ("open example.com", "open example.com"),
        ("zoom in, okay?", "zoom in"),
        ("okay, open example.cool, thanks", "open example.cool"),
    ],
)
def test_trim_takes_the_small_talk_off_the_edges(said, command):
    """What stands in the middle stays, as part of what was said."""
    assert conversation.trim(said) == command


@pytest.mark.parametrize(
    ("dictated", "typed"),
    [
        ("So, um, I think.", "So, I think."),
        ("Uh, the plan is fine.", "The plan is fine."),
        ("I think, um.", "I think."),
        ("We had, uh, hmm, three.", "We had, three."),
        ("Okay, yes, thank you.", "Okay, yes, thank you."),
        ("Umbrella and hummus.", "Umbrella and hummus."),
        ("um", ""),
    ],
)
def test_without_hesitations_keeps_every_word_that_means_something(dictated, typed):
    assert conversation.without_hesitations(dictated) == typed


def test_the_active_language_and_english_are_both_small_talk(german):
    assert conversation.is_small_talk("Ja, alles klar, danke.")
    assert conversation.is_small_talk("okay, thanks")
    assert conversation.trim("Ähm, öffne Firefox, bitte.") == "öffne Firefox"
    assert conversation.without_hesitations("Also, äh, morgen.") == "Also, morgen."


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        ("Thank you very much.", "You're welcome."),
        ("Okay, thanks.", "You're welcome."),
        ("Hello!", "Hello!"),
        ("Hi, how are you doing?", "I'm fine, thanks."),
    ],
)
def test_thanks_greetings_and_how_are_you_get_a_reply(said, answer):
    assert conversation.reply(said) == answer


@pytest.mark.parametrize(
    "said", ["Yeah.", "Mm-hmm.", "You\u2019re welcome.", "Hello, open files", "hi-fi"]
)
def test_other_words_get_no_reply(said):
    """Listening needs no answer, and neither does a command or a reply of ours."""
    assert conversation.reply(said) is None


@pytest.mark.parametrize(
    "said", ["Hallo!", "Wie geht's dir?", "Danke schön.", "Gern geschehen."]
)
def test_the_active_language_gets_its_replies_recognized(german, said):
    assert conversation.is_small_talk(said)


@pytest.mark.parametrize("language", ["en", "de", "it", "fr", "es"])
def test_every_reply_is_small_talk_in_its_own_language(language, monkeypatch):
    """So the open mic hearing a reply back doesn't take it for a command.

    The base plugin's commands get every phrase before the small talk step, and
    its help and exit react to a single word, as in "glad to help" or "ciao".
    """
    caches = (conversation.pattern, conversation.edges, conversation.hesitations)
    for cached in caches:
        cached.cache_clear()
    monkeypatch.setattr(
        conversation, "vocabulary", lambda: Vocabulary(conversation.__file__, language)
    )
    replies = [
        answer for answers in conversation.REPLIES.values() for answer in answers
    ]
    count = len(replies)
    if language != "en":
        po = Path(conversation.__file__).with_name("locale") / language / "LC_MESSAGES"
        catalog = polib.pofile(str(po / "core.po"))
        replies = [entry.msgstr for entry in catalog if entry.msgid in replies]

    assert len(replies) == count
    assert all(conversation.is_small_talk(reply) for reply in replies), replies
    base = Vocabulary(str(BASE_PLUGIN), language)
    commands = {key for table in base.tables for key in table.get("commands", {})}
    heard = [(r, key) for r in replies for key in commands if base.says(r.lower(), key)]
    assert not heard, "A reply heard back would be a command, as help or exit."
    for cached in caches:
        cached.cache_clear()


def test_trim_start_keeps_the_end_that_may_belong_to_the_command():
    assert conversation.trim_start("Okay, search thank you") == "search thank you"


@pytest.mark.parametrize(
    ("said", "commands"),
    [
        ("okay, search thank you", ["search thank you", "search"]),
        ("um, scroll down", ["scroll down"]),
        ("scroll down", []),
        ("yeah, thanks", []),
    ],
)
def test_commands_in_small_talk_come_with_the_end_kept_first(said, commands):
    assert conversation.commands_in(said) == commands


def test_trim_gives_up_on_overlapping_small_talk_at_once(german):
    """ "danke schön", "danke" and "schön" overlap; a long command stays quick."""
    said = "scroll " + "danke schön " * 200 + "down"

    assert conversation.trim(said) == said


@pytest.mark.parametrize(
    ("dictated", "typed"),
    [
        ("Er kommt morgen.", "Er kommt morgen."),
        ("Wir treffen uns um drei.", "Wir treffen uns um drei."),
        ("Äh, wir treffen uns, ähm, um drei.", "Wir treffen uns, um drei."),
    ],
)
def test_only_the_active_languages_hesitations_are_taken_out(german, dictated, typed):
    """English "er" and "um" are real words in German."""
    assert conversation.without_hesitations(dictated) == typed


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        ("Good morning!", "Good morning!"),
        ("Good afternoon.", "Good afternoon!"),
        ("Good evening!", "Good evening!"),
    ],
)
def test_a_greeting_for_the_time_of_day_gets_the_same_one_back(said, answer):
    """At whatever hour: it's the user's greeting that's answered."""
    assert conversation.reply(said, hour=3) == answer


@pytest.mark.parametrize(
    ("hour", "answers"),
    [
        (8, {"Hello!", "Hi there!", "Good morning!"}),
        (15, {"Hello!", "Hi there!", "Good afternoon!"}),
        (20, {"Hello!", "Hi there!", "Good evening!"}),
        (2, {"Hello!", "Hi there!"}),
    ],
)
def test_hello_may_be_answered_for_the_time_of_day(monkeypatch, hour, answers):
    monkeypatch.setattr(conversation.random, "choice", set)

    assert conversation.reply("Hello.", hour=hour) == answers


def test_the_same_thanks_never_get_the_same_reply_twice_in_a_row():
    replies = [conversation.reply("Thanks!") for _ in range(4)]

    assert replies == ["You're welcome.", "Anytime.", "You're welcome.", "Anytime."]


def test_replies_come_at_random(monkeypatch):
    """Not in a fixed turn: any of a kind's replies but the last one may come."""
    monkeypatch.undo()
    conversation.last_replies.clear()
    thanks = conversation.REPLIES["thanks"]

    assert {conversation.reply("Thank you.") for _ in range(50)} == set(thanks)


def test_hello_at_the_current_hour_gets_a_greeting():
    assert conversation.reply("Hi.") in {
        answer
        for kind in ("greeting", "morning", "afternoon", "evening")
        for answer in conversation.REPLIES[kind]
    }


@pytest.fixture
def portuguese(monkeypatch):
    """A language EasySpeak has no core vocabulary table for."""
    caches = (conversation.pattern, conversation.edges, conversation.hesitations)
    for cached in caches:
        cached.cache_clear()
    monkeypatch.setattr(
        conversation, "vocabulary", lambda: Vocabulary(conversation.__file__, "pt")
    )
    yield
    for cached in caches:
        cached.cache_clear()


@pytest.mark.parametrize("dictated", ["Eu quero um café.", "Bem, então, vamos."])
def test_a_language_without_a_table_keeps_its_words_and_commas(portuguese, dictated):
    """No English hesitations stand in: "um" is "a" in Portuguese."""
    assert conversation.without_hesitations(dictated) == dictated


def test_the_english_small_talk_still_works_without_a_table(portuguese):
    assert conversation.is_small_talk("Okay, thanks.")


@pytest.mark.parametrize(
    ("said", "answer"),
    [("Thank  you.", "You're welcome."), ("Good, morning!", "Good morning!")],
)
def test_small_talk_spelled_loosely_still_gets_its_reply(said, answer):
    """A reply comes for what counts as small talk, spaces and commas as they fall."""
    assert conversation.reply(said) == answer


@pytest.mark.parametrize(
    ("said", "means"),
    [
        ("Yes.", True),
        ("Yes, please.", True),
        ("Sure!", True),
        ("Of course.", True),
        ("No, thanks.", False),
        ("Nope.", False),
        ("Not now.", False),
        ("Thanks.", None),
        ("Yes, no.", None),
        ("open files", None),
    ],
)
def test_answer_tells_yes_from_no(said, means):
    """A yes or a no, and no answer for neither, both, or what's no small talk."""
    assert conversation.answer(said) is means


@pytest.mark.parametrize(
    ("said", "means"), [("Ja, gerne.", True), ("Nein danke.", False), ("Yes.", True)]
)
def test_answer_in_the_active_language_and_english(german, said, means):
    assert conversation.answer(said) is means
