"""Summary cards for the family's documents (Knowledge > Documents)."""

import uuid
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.api.dependencies import CurrentTenant, DbSession
from app.api.schemas import RequestModel
from app.database.entities import DocumentCard
from app.files import cards
from app.inbox.service import is_parent

router = APIRouter(tags=["documents"])


class DetailIn(RequestModel):
    label: str = Field(min_length=1, max_length=60)
    value: str = Field(min_length=1, max_length=200)


class CardIn(RequestModel):
    kind: cards.Kind = "other"
    title: str = Field(min_length=1, max_length=200)
    provider: str = Field(default="", max_length=120)
    reference: str = Field(default="", max_length=120)
    start_date: date | None = None
    end_date: date | None = None
    end_label: Literal["renews", "expires", "due", "ends"] = "renews"
    summary: str = Field(default="", max_length=600)
    details: list[DetailIn] = Field(default_factory=list[DetailIn], max_length=cards.MAX_DETAILS)
    confirm: bool = False


class CardOut(BaseModel):
    id: uuid.UUID
    stored_object_id: uuid.UUID
    filename: str
    status: str
    kind: str
    title: str
    provider: str
    reference: str
    start_date: date | None
    end_date: date | None
    end_label: str
    summary: str
    details: list[dict[str, Any]]
    previous: dict[str, Any] | None
    has_reminder: bool
    confirmed_at: datetime | None


class CardsOut(BaseModel):
    cards: list[CardOut]
    can_change: bool


def _out(card: DocumentCard) -> CardOut:
    return CardOut(
        id=card.id,
        stored_object_id=card.stored_object_id,
        filename=card.filename,
        status=card.status,
        kind=card.kind,
        title=card.title,
        provider=card.provider,
        reference=card.reference,
        start_date=card.start_date,
        end_date=card.end_date,
        end_label=card.end_label,
        summary=card.summary,
        details=card.details,
        previous=card.previous,
        has_reminder=card.reminder_id is not None,
        confirmed_at=card.confirmed_at,
    )


@router.get("/documents/cards")
async def list_cards(session: DbSession, ctx: CurrentTenant) -> CardsOut:
    return CardsOut(
        cards=[_out(c) for c in await cards.list_cards(session, ctx)], can_change=is_parent(ctx)
    )


@router.put("/documents/cards/{card_id}")
async def save_card(
    card_id: uuid.UUID, body: CardIn, session: DbSession, ctx: CurrentTenant
) -> CardOut:
    """A parent's corrections; with confirm, the card's date makes a reminder."""
    draft = cards.Draft(
        kind=body.kind,
        title=body.title,
        provider=body.provider,
        reference=body.reference,
        start_date=body.start_date,
        end_date=body.end_date,
        end_label=body.end_label,
        summary=body.summary,
        details=[cards.Detail(label=d.label, value=d.value) for d in body.details],
    )
    return _out(await cards.save_card(session, ctx, card_id, draft, confirm=body.confirm))


@router.post("/documents/cards/{card_id}/dismiss")
async def dismiss_card(card_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> CardOut:
    """Not a key document: no card, no reminder."""
    return _out(await cards.dismiss_card(session, ctx, card_id))


@router.post("/documents/cards/{card_id}/reread", status_code=status.HTTP_202_ACCEPTED)
async def reread_card(card_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    """Read the document again and redraft the card (in the background)."""
    await cards.reread(session, ctx, card_id)
