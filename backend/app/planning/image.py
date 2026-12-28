"""The week as a picture (PNG), for the family WhatsApp group.

Days across the top, a row per person showing where they are, with drop-offs and
pick-ups marked in their row, then a dinner row and the week's notes. Drawn with
Pillow's built-in font, so no font files or browser are needed on the server.
"""

import io
import re
from datetime import date

from PIL import Image, ImageDraw, ImageFont

from app.planning.service import EVERYONE, DayEvent, WeekView

Colour = tuple[int, int, int]

WIDTH = 2000
MARGIN = 32
LABEL_WIDTH = 170
LINE = 26
PAD = 10
BACKGROUND: Colour = (248, 250, 252)
INK: Colour = (15, 23, 42)
MUTED: Colour = (100, 116, 139)
GRID: Colour = (226, 232, 240)
CARD: Colour = (255, 255, 255)
LIFT: Colour = (180, 83, 9)  # amber: drop-offs and pick-ups
DINNER: Colour = (21, 128, 61)  # green
# A colour per person's row label (the same order every week).
PALETTE: list[Colour] = [
    (79, 70, 229),
    (219, 39, 119),
    (14, 116, 144),
    (202, 138, 4),
    (124, 58, 237),
    (22, 163, 74),
    (220, 38, 38),
    (71, 85, 105),
]

Font = ImageFont.FreeTypeFont | ImageFont.ImageFont


def _font(size: int) -> Font:
    return ImageFont.load_default(size=size)


def _wrap(text: str, font: Font, width: float) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        current = ""
        for word in paragraph.split():
            candidate = f"{current} {word}".strip()
            if font.getlength(candidate) <= width or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines


def _event_text(e: DayEvent) -> str:
    when = "All day" if e.all_day else f"{e.start:%H:%M}"
    # The place's name, not its full address ("Boat Club, Thameside, Laleham, ...").
    place = re.split(r"[,\n]", e.location, maxsplit=1)[0].strip()
    where = f" @ {place}" if place else ""
    return f"{when} {e.title}{where}"


def _cell(view: WeekView, person: str, day: date) -> list[tuple[str, Colour]]:
    """What goes in one person's cell for one day: events, then their lifts."""
    entries: list[tuple[str, Colour]] = [
        (_event_text(e), INK) for e in view.events.get((person, day), [])
    ]
    for lift in view.plan.lifts:
        if lift.day == day and lift.person.casefold() == person.casefold():
            at = f" {lift.time}" if lift.time else ""
            label = "Drop-off" if lift.kind == "drop-off" else "Pick-up"
            entries.append((f"{label}{at}: {lift.driver}", LIFT))
        elif lift.day == day and lift.driver.casefold() == person.casefold():
            # The driver's own row shows the job too, so each row is that person's day.
            verb = "Drop off" if lift.kind == "drop-off" else "Pick up"
            at = f" {lift.time}" if lift.time else ""
            entries.append((f"{verb} {lift.person}{at}", LIFT))
    return entries


def render(view: WeekView, title: str = "") -> bytes:
    small, body, heading, big = _font(20), _font(22), _font(26), _font(40)
    column = (WIDTH - 2 * MARGIN - LABEL_WIDTH) / 7
    text_width = column - 2 * PAD
    week = view.plan.week_start
    people = view.people or [EVERYONE]

    # Lay out first (row heights depend on the text), then draw.
    rows: list[tuple[str, list[list[tuple[str, Colour]]], int]] = []
    for person in people:
        cells: list[list[tuple[str, Colour]]] = []
        tallest = 1
        for day in view.days:
            lines: list[tuple[str, Colour]] = []
            for text, colour in _cell(view, person, day):
                lines += [(line, colour) for line in _wrap(text, body, text_width)]
            cells.append(lines)
            tallest = max(tallest, len(lines))
        rows.append((person, cells, tallest * LINE + 2 * PAD))
    dinners: list[list[str]] = []
    for day in view.days:
        meal = next((m for m in view.plan.meals if m.day == day), None)
        text = (meal.dinner + (f"\n({meal.cook})" if meal.cook else "")) if meal else ""
        dinners.append(_wrap(text, body, text_width))
    dinner_height = max(1, *(len(d) for d in dinners)) * LINE + 2 * PAD
    notes = _wrap(view.plan.notes, body, WIDTH - 2 * MARGIN - 2 * PAD) if view.plan.notes else []

    header_height = 110
    day_row = 56
    height = (
        header_height
        + day_row
        + sum(h for _, _, h in rows)
        + dinner_height
        + (len(notes) * LINE + 2 * PAD + 50 if notes else 0)
        + MARGIN
    )
    image = Image.new("RGB", (WIDTH, int(height)), BACKGROUND)
    draw = ImageDraw.Draw(image)
    last = view.days[-1]
    draw.text(
        (MARGIN, MARGIN),
        title or f"Week of {week.day} {week:%b} to {last.day} {last:%b %Y}",
        font=big,
        fill=INK,
    )
    draw.text(
        (MARGIN, MARGIN + 52),
        "Drop-offs and pick-ups in amber · dinners in green",
        font=small,
        fill=MUTED,
    )

    top = header_height
    left = MARGIN + LABEL_WIDTH
    for n, day in enumerate(view.days):
        x = left + n * column
        draw.text((x + PAD, top + 14), f"{day:%a} {day.day}", font=heading, fill=INK)
    top += day_row

    for index, (person, cells, row_height) in enumerate(rows):
        colour = MUTED if person == EVERYONE else PALETTE[index % len(PALETTE)]
        draw.rectangle((MARGIN, top, WIDTH - MARGIN, top + row_height), fill=CARD, outline=GRID)
        draw.rectangle((MARGIN, top, MARGIN + 8, top + row_height), fill=colour)
        for line_no, line in enumerate(_wrap(person, heading, LABEL_WIDTH - 24)):
            draw.text((MARGIN + 18, top + PAD + line_no * 30), line, font=heading, fill=colour)
        for n, lines in enumerate(cells):
            x = left + n * column
            draw.line((x, top, x, top + row_height), fill=GRID)
            for line_no, (line, ink) in enumerate(lines):
                draw.text((x + PAD, top + PAD + line_no * LINE), line, font=body, fill=ink)
        top += row_height

    draw.rectangle((MARGIN, top, WIDTH - MARGIN, top + dinner_height), fill=CARD, outline=GRID)
    draw.rectangle((MARGIN, top, MARGIN + 8, top + dinner_height), fill=DINNER)
    draw.text((MARGIN + 18, top + PAD), "Dinner", font=heading, fill=DINNER)
    for n, dinner in enumerate(dinners):
        x = left + n * column
        draw.line((x, top, x, top + dinner_height), fill=GRID)
        for line_no, line in enumerate(dinner or ["-"]):
            draw.text(
                (x + PAD, top + PAD + line_no * LINE),
                line,
                font=body,
                fill=DINNER if dinner else MUTED,
            )
    top += dinner_height

    if notes:
        top += 24
        draw.text((MARGIN, top), "Notes", font=heading, fill=INK)
        top += 34
        for line_no, line in enumerate(notes):
            draw.text((MARGIN + PAD, top + line_no * LINE), line, font=body, fill=INK)

    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()
