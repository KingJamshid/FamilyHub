"""Turn a written reply into text that reads aloud naturally.

Replies are written for the screen: **bold**, bullet lists, en dashes in times,
links, emoji. Read as-is, a speech engine says some of that out loud and runs list items
together. This keeps the words and turns the rest into spoken English and pauses.
"""

import re
import unicodedata

_DASHES = r"\N{EN DASH}\N{EM DASH}"
_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")  # [text](url) -> text
# A link ends before any punctuation that closes the sentence or clause after it.
_URL = re.compile(r"\b(?:https?://|www\.)\S+?(?=[.,;:!?)]*(?:\s|$))")
_CODE = re.compile(r"`{1,3}([^`]*)`{1,3}")
_EMPHASIS = re.compile(r"(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1")
_BULLET = re.compile(r"^\s*(?:[-*\N{BULLET}\N{TRIANGULAR BULLET}]|\d{1,2}[.)])\s+")
_HEADING = re.compile(r"^\s*#{1,6}\s*")
_QUOTE = re.compile(r"^\s*>\s?")
# Number ranges with any dash ("10:00 to 11:00", "18-25 July"), and en/em dash ranges
# between a word and a number ("30 Dec to 2 Jan").
_RANGE = re.compile(rf"(\d)\s*[{_DASHES}-]\s*(\d)")
_WORD_RANGE = re.compile(rf"(\w)\s*[{_DASHES}]\s*(\d)")
_DASH = re.compile(rf"\s+[{_DASHES}-]\s+|[{_DASHES}]")
_TIME = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_SLASH_WORDS = re.compile(r"(?<=[A-Za-z])/(?=[A-Za-z])")
_LEFTOVER = re.compile(r"[*_#|>~^=\\]+")
_SPACES = re.compile(r"[ \t]+")
_MONTHS = {
    "jan": "January", "feb": "February", "mar": "March", "apr": "April", "jun": "June",
    "jul": "July", "aug": "August", "sep": "September", "sept": "September",
    "oct": "October", "nov": "November", "dec": "December",
}  # fmt: skip
_DAYS = {
    "mon": "Monday", "tue": "Tuesday", "tues": "Tuesday", "wed": "Wednesday",
    "thu": "Thursday", "thur": "Thursday", "thurs": "Thursday", "fri": "Friday",
    "sat": "Saturday", "sun": "Sunday",
}  # fmt: skip
# Only next to a number ("30 Dec", "Wed 30"), so "I sat down" is left alone.
_SHORT_MONTH = re.compile(r"(?<=\d )(" + "|".join(_MONTHS) + r")\b\.?", re.IGNORECASE)
_SHORT_DAY = re.compile(r"\b(" + "|".join(_DAYS) + r")\b\.?(?= \d)", re.IGNORECASE)
_ABBREVIATIONS = {
    r"\be\.g\.": "for example",
    r"\bi\.e\.": "that is",
    r"\betc\.": "and so on",
    r"\bvs\.?\b": "versus",
    r"&": " and ",
    r"\+": " plus ",
    r"%": " percent",
}


def _spoken_time(match: re.Match[str]) -> str:
    hour, minute = int(match.group(1)), int(match.group(2))
    suffix = "am" if hour < 12 else "pm"
    hour12 = hour % 12 or 12
    if hour == 12 and minute == 0:
        return "midday"
    if hour == 0 and minute == 0:
        return "midnight"
    return f"{hour12} {suffix}" if minute == 0 else f"{hour12}:{minute:02d} {suffix}"


def _no_symbols(text: str) -> str:
    # Emoji and other pictographs ("So"), plus the joiners and variation selectors
    # that build them.
    joiners = {"\N{ZERO WIDTH JOINER}", "\N{VARIATION SELECTOR-16}", "\N{VARIATION SELECTOR-15}"}
    return "".join(ch for ch in text if unicodedata.category(ch) != "So" and ch not in joiners)


def speakable(text: str) -> str:
    text = _no_symbols(text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = _CODE.sub(r"\1", text)
    lines: list[str] = []
    for raw in text.splitlines():
        line = _QUOTE.sub("", _HEADING.sub("", _BULLET.sub("", raw)))
        line = _EMPHASIS.sub(r"\2", line).strip()
        if not line:
            continue
        # Each line (a list item, a heading) is its own sentence, so it gets a pause.
        if line[-1] not in ".!?:;,":
            line += "."
        lines.append(line)
    text = " ".join(lines)
    text = _RANGE.sub(r"\1 to \2", text)
    text = _WORD_RANGE.sub(r"\1 to \2", text)
    text = _SHORT_MONTH.sub(lambda m: _MONTHS[m.group(1).lower()], text)
    text = _SHORT_DAY.sub(lambda m: _DAYS[m.group(1).lower()], text)
    text = _TIME.sub(_spoken_time, text)
    text = _DASH.sub(", ", text)
    text = _SLASH_WORDS.sub(" or ", text)
    for pattern, spoken in _ABBREVIATIONS.items():
        text = re.sub(pattern, spoken, text, flags=re.IGNORECASE)
    text = _LEFTOVER.sub(" ", text)
    text = re.sub(r"\(\s*", ", ", text)
    text = re.sub(r"\s*\)", ",", text)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)
    text = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", text)  # ", ," -> ","
    text = re.sub(r",\s*([.!?])", r"\1", text)
    text = re.sub(r":\.", ".", text)
    return _SPACES.sub(" ", text).strip(" ,")
