"""Permission-filtered retrieval (BUILD_SPEC §15, §67.3).

Every query composes the central access clauses, so filtering happens in PostgreSQL
before results exist in Python, let alone in a prompt. RLS enforces the same
boundaries underneath. We never retrieve broadly and ask the model to decide what it
may see.
"""

import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import Select, and_, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.entities import DocumentChunk, Fact, Memory, StoredObject, Vault
from app.memory.service import embed_text
from app.models.router import ModelRouter
from app.tenancy.context import TenantContext
from app.tenancy.policies import fact_read_clause, memory_read_clause, vault_read_clause

MAX_MEMORIES = 8
MAX_FACTS = 10
MAX_CHUNKS = 4
# Cosine distance cut-offs (0 = identical). Loose enough for paraphrases.
MEMORY_MAX_DISTANCE = 0.75
CHUNK_MAX_DISTANCE = 0.75
# Each search contributes this many candidates before fusion; RRF_K is the usual constant.
CANDIDATES = 12
RRF_K = 60

_STOPWORDS = {
    "what",
    "when",
    "where",
    "which",
    "who",
    "whom",
    "whose",
    "why",
    "how",
    "the",
    "and",
    "for",
    "are",
    "was",
    "were",
    "is",
    "our",
    "your",
    "you",
    "with",
    "that",
    "this",
    "have",
    "has",
    "does",
    "did",
    "about",
    "tell",
    "please",
    "jarvis",
    "can",
    "could",
    "would",
}


def keywords(text: str) -> list[str]:
    words = re.findall(r"[a-zA-Z0-9]+", text.lower())
    return [w for w in words if len(w) >= 3 and w not in _STOPWORDS][:8]


@dataclass(frozen=True, slots=True)
class Source:
    kind: str  # "memory" | "fact" | "document" | "calendar"
    id: uuid.UUID
    label: str
    text: str
    scope: str

    def as_json(self) -> dict[str, str]:
        return {"kind": self.kind, "id": str(self.id), "label": self.label, "scope": self.scope}


@dataclass
class RetrievedContext:
    memories: list[Source] = field(default_factory=list[Source])
    facts: list[Source] = field(default_factory=list[Source])
    documents: list[Source] = field(default_factory=list[Source])
    # Calendar entries found for the question (app/agent/calendar_context.py).
    calendar: str | None = None
    calendars: list[Source] = field(default_factory=list[Source])

    @property
    def sources(self) -> list[Source]:
        return [*self.facts, *self.memories, *self.documents, *self.calendars]


def _scope(visibility: str) -> str:
    return "family" if visibility == "family_shared" else "personal"


async def retrieve(
    session: AsyncSession,
    ctx: TenantContext,
    router: ModelRouter,
    query: str,
    *,
    family_only: bool = False,
) -> RetrievedContext:
    """`family_only`: for an answer the whole family sees (the family WhatsApp group):
    only family-shared memories and facts, and the family vault's documents."""
    result = RetrievedContext()
    memory_scope = memory_read_clause(ctx)
    fact_scope = fact_read_clause(ctx)
    if family_only:
        memory_scope = and_(memory_scope, Memory.visibility == "family_shared")
        fact_scope = and_(fact_scope, Fact.visibility == "family_shared")
    terms = keywords(query)
    vector, _model = await embed_text(router, query)

    # Memories: semantic when embeddings exist, plus keyword matches either way.
    seen: set[uuid.UUID] = set()
    if vector is not None:
        distance = Memory.embedding.cosine_distance(vector)
        rows = (
            await session.execute(
                select(Memory)
                .where(memory_scope, Memory.embedding.is_not(None))
                .where(distance < MEMORY_MAX_DISTANCE)
                .order_by(distance)
                .limit(MAX_MEMORIES)
            )
        ).scalars()
        for m in rows:
            seen.add(m.id)
            result.memories.append(
                Source("memory", m.id, m.content[:60], m.content, _scope(m.visibility))
            )
    if terms and len(result.memories) < MAX_MEMORIES:
        rows = (
            await session.execute(
                select(Memory)
                .where(memory_scope)
                .where(or_(*(Memory.content.ilike(f"%{t}%") for t in terms)))
                .order_by(Memory.importance.desc(), Memory.updated_at.desc())
                .limit(MAX_MEMORIES)
            )
        ).scalars()
        for m in rows:
            if m.id not in seen and len(result.memories) < MAX_MEMORIES:
                seen.add(m.id)
                result.memories.append(
                    Source("memory", m.id, m.content[:60], m.content, _scope(m.visibility))
                )

    # Facts: exact, structured lookup by keyword.
    if terms:
        facts = (
            await session.execute(
                select(Fact)
                .where(fact_scope)
                .where(
                    or_(
                        *(Fact.subject.ilike(f"%{t}%") for t in terms),
                        *(Fact.attribute.ilike(f"%{t}%") for t in terms),
                    )
                )
                .limit(MAX_FACTS)
            )
        ).scalars()
        for f in facts:
            text = f"{f.subject} - {f.attribute}: {f.value}"
            result.facts.append(Source("fact", f.id, text[:60], text, _scope(f.visibility)))

    # Document cards (app/files/cards.py): a document's key details, exactly as checked
    # by a parent. Not in the family group, like the file share's documents.
    if terms and not family_only:
        from app.files.cards import describe, matching  # local: cards import the inbox

        for card in await matching(session, ctx, terms):
            text = describe(card)
            result.facts.append(Source("fact", card.id, card.title[:60], text, "document"))

    # Document passages from vaults the member can read (and only live documents).
    # Hybrid search: by meaning (embeddings) and by words (full-text), merged with
    # reciprocal-rank fusion so a passage either search ranks highly comes first.
    # Keyword search still works when no embedding model is configured.
    def readable() -> Select[DocumentChunk, str]:
        return (
            select(DocumentChunk, StoredObject.filename)
            .join(StoredObject, StoredObject.id == DocumentChunk.stored_object_id)
            .join(Vault, Vault.id == StoredObject.vault_id)
            .where(vault_read_clause(ctx), StoredObject.deleted_at.is_(None))
            .where(Vault.vault_type == "tenant" if family_only else true())
        )

    ranked: list[list[tuple[DocumentChunk, str]]] = []
    if vector is not None:
        distance = DocumentChunk.embedding.cosine_distance(vector)
        rows = await session.execute(
            readable()
            .where(DocumentChunk.embedding.is_not(None), distance < CHUNK_MAX_DISTANCE)
            .order_by(distance)
            .limit(CANDIDATES)
        )
        ranked.append([(c, f) for c, f in rows])
    if terms:
        tsquery = func.websearch_to_tsquery("english", " OR ".join(terms))
        rank = func.ts_rank_cd(DocumentChunk.search, tsquery)
        rows = await session.execute(
            readable()
            .where(DocumentChunk.search.op("@@")(tsquery))
            .order_by(rank.desc())
            .limit(CANDIDATES)
        )
        ranked.append([(c, f) for c, f in rows])
        if len(terms) >= 2:
            # Any word matches most pages of a long policy ("policy" is everywhere), so
            # also rank passages with all the words, and with them as a phrase ("policy
            # number: PN-4400123-07"), which is how key details are labelled.
            for together in (
                func.phraseto_tsquery("english", " ".join(terms)),
                func.plainto_tsquery("english", " ".join(terms)),
            ):
                rows = await session.execute(
                    readable()
                    .where(DocumentChunk.search.op("@@")(together))
                    .order_by(func.ts_rank_cd(DocumentChunk.search, together).desc())
                    .limit(CANDIDATES)
                )
                ranked.append([(c, f) for c, f in rows])
    for chunk, filename in fuse(ranked)[:MAX_CHUNKS]:
        result.documents.append(
            Source("document", chunk.stored_object_id, filename, chunk.content, "document")
        )
    return result


def fuse(rankings: list[list[tuple[DocumentChunk, str]]]) -> list[tuple[DocumentChunk, str]]:
    """Reciprocal-rank fusion: score = sum of 1 / (60 + rank) over the rankings."""
    scores: dict[uuid.UUID, float] = {}
    items: dict[uuid.UUID, tuple[DocumentChunk, str]] = {}
    for ranking in rankings:
        for position, (chunk, filename) in enumerate(ranking):
            scores[chunk.id] = scores.get(chunk.id, 0.0) + 1.0 / (RRF_K + position + 1)
            items[chunk.id] = (chunk, filename)
    return [items[i] for i in sorted(scores, key=lambda i: scores[i], reverse=True)]
