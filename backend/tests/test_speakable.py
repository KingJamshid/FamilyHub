"""Replies are cleaned before they're read aloud: no punctuation spoken, natural pauses."""

import pytest

from app.voice.speakable import speakable

EN_DASH, EM_DASH = "\N{EN DASH}", "\N{EM DASH}"


@pytest.mark.parametrize(
    ("written", "spoken"),
    [
        (
            f"Ayda's next football session is **Saturday, 2 January at 10:00{EN_DASH}11:00**"
            f" {EM_DASH} it's a training session.",
            "Ayda's next football session is Saturday, 2 January at 10 am to 11 am, it's a"
            " training session.",
        ),
        (
            "It's possible that:\n\n- Her football isn't scheduled\n- It has another name",
            "It's possible that: Her football isn't scheduled. It has another name.",
        ),
        (
            f"Isle of white (30 Dec{EN_DASH}2 Jan), back Wed 2 Jan at 18:30",
            "Isle of white, 30 December to 2 January, back Wednesday 2 January at 6:30 pm.",
        ),
        (
            "See [the club site](https://example.org/kit) or https://example.org, e.g. kit & times",
            "See the club site or a link, for example kit and times.",
        ),
        ("## Plan\n1. Pick up/drop off at 06:45", "Plan. Pick up or drop off at 6:45 am."),
        (
            "Lunch at 12:00, home by 00:00 \N{ROWBOAT}\N{VARIATION SELECTOR-16}",
            "Lunch at midday, home by midnight.",
        ),
        ("I sat down on the mat.", "I sat down on the mat."),  # "sat" isn't a day here
    ],
)
def test_written_replies_read_naturally(written: str, spoken: str) -> None:
    assert speakable(written) == spoken


def test_nothing_is_left_to_be_read_as_a_symbol() -> None:
    text = speakable("**Note:** _see_ `this` | > quoted # tag ~ ^ = \\")
    assert not set(text) & set("*_`|>#~^=\\")
