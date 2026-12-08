"""Unit tests for deterministic caller hangup and assistant farewell detection."""

import pytest

from worker.main import detect_assistant_farewell, detect_user_hangup_intent


@pytest.mark.parametrize(
    "utterance",
    [
        "it's done",
        "It's done, stop the call",
        "I'm done, thank you",
        "please stop the call",
        "end the call please",
        "hang up now",
        "Okay, that's all for today.",
        "Nothing else, goodbye!",
        "Bye!",
        "Allah hafiz",
        "call band kar dein",
        "Done.",
    ],
)
def test_detect_user_hangup_intent_matches_closing_phrases(utterance: str) -> None:
    assert detect_user_hangup_intent(utterance) is True


@pytest.mark.parametrize(
    "utterance",
    [
        "",
        "Hi, I want to get scaling done on my teeth",
        "I haven't done a dental checkup in two years",
        "Can you check availability for December 10th?",
        "Yes, this is correct. Please book the appointment.",
        "Main 10 December ko available hoon.",
    ],
)
def test_detect_user_hangup_intent_avoids_false_positives(utterance: str) -> None:
    assert detect_user_hangup_intent(utterance) is False


@pytest.mark.parametrize(
    "reply,expected",
    [
        ("You're all set! Have a great day, goodbye!", True),
        ("Thanks for calling Acme Dental, take care!", True),
        ("Allah hafiz!", True),
        ("Hi, thanks for calling Acme Dental! This is Maya. How can I help?", False),
        ("Great, I have you down for 10:30 AM on December 10th.", False),
    ],
)
def test_detect_assistant_farewell(reply: str, expected: bool) -> None:
    assert detect_assistant_farewell(reply) is expected
