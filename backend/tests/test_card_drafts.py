"""Reading the model's card draft (no database, no model)."""

import json
from datetime import date

from app.files.cards import parse


def test_a_slightly_long_draft_is_trimmed_not_lost() -> None:
    raw = {
        "key_document": True,
        "kind": "insurance",
        "title": "Car insurance",
        "provider": "Example Insure",
        "reference": "PN-4400123-07",
        "end_date": "2027-03-22",
        "end_label": "expires",
        "summary": "x" * 900,  # too long
        "details": [{"label": f"Detail {n}", "value": "v"} for n in range(12)],  # too many
    }
    draft = parse("Here you go:\n```json\n" + json.dumps(raw) + "\n```")
    assert draft is not None
    assert draft.reference == "PN-4400123-07" and draft.end_date == date(2027, 3, 22)
    assert len(draft.summary) == 600 and len(draft.details) == 8


def test_invalid_values_are_dropped() -> None:
    raw = {"kind": "spaceship", "end_label": "explodes", "end_date": "next March", "title": "Thing"}
    draft = parse(json.dumps(raw))
    assert draft is not None
    assert (draft.kind, draft.end_label, draft.end_date) == ("other", "renews", None)
    assert parse("no json here") is None
