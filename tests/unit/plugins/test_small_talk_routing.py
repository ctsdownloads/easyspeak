"""Tests for small talk routed past the real base plugin."""

import importlib
from unittest.mock import patch

import pytest
from easyspeak.core import conversation
from easyspeak.core.main import EasySpeak

base = importlib.import_module("easyspeak.plugins.base")
REPLIES = [answer for answers in conversation.REPLIES.values() for answer in answers]


@pytest.fixture
def easy():
    """EasySpeak with the base plugin, its help not shown for real."""
    easy = EasySpeak()
    easy.plugins = [base]
    with patch.object(base, "show_help") as show_help, patch.object(easy, "speak"):
        easy.show_help = show_help
        yield easy


@pytest.mark.parametrize("reply", REPLIES)
@patch("time.time", return_value=101.0)
def test_a_reply_heard_back_does_nothing(_time, easy, reply):
    """Within the quiet window after a reply, its echo is no command either."""
    easy.last_reply_time = 100.0

    assert easy.route_command(reply) is True

    easy.show_help.assert_not_called()
    easy.speak.assert_not_called()


@pytest.mark.parametrize("said", ["Thanks!", "Hello!", "How are you?"])
def test_small_talk_gets_its_reply_past_the_base_plugin(easy, said):
    assert easy.route_command(said) is True

    easy.show_help.assert_not_called()
    assert easy.speak.call_args.args[0] in REPLIES
