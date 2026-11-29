"""Entity and relation extraction: the LLM reads batches of chunks, and the result is checked.

`extract()` asks for every batch first and writes once, in a single transaction, so a document's
relations are always replaced as a whole. A reply that is not valid is asked for again once; a
second failure raises, so the job retries.
"""

import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, ValidationError

from app.config import Settings, get_settings
from app.db import Database, fetch_all
from app.llm import chat_model
from app.normalize import normalize, relation_type

log = logging.getLogger("taskmaster.agent.extraction")

BATCH_SIZE = 8
MAX_ENTITIES = 50
MAX_RELATIONS = 100
RETRY_MESSAGE = "Your previous reply was not valid JSON. Reply with JSON only."
PROMPT_PATH = Path(__file__).parent / "prompts" / "extract.md"

Kind = Literal["person", "organization", "place", "product", "project", "event", "concept"]
EntityKey = tuple[str, str]  # (kind, normalized name)


class ExtractionError(RuntimeError):
    """The model could not give a valid reply. The ingest job retries."""


class Entity(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    kind: Kind


class Relation(BaseModel):
    source: str
    target: str
    type: str
    chunk_id: str


class Reply(BaseModel):
    """The shape of the whole reply. Each item is checked on its own, so one bad item is dropped
    without losing the rest."""

    entities: list[Any] = Field(max_length=MAX_ENTITIES)
    relations: list[Any] = Field(max_length=MAX_RELATIONS)


@dataclass(frozen=True)
class RelationRow:
    source: EntityKey
    target: EntityKey
    type: str
    chunk_id: str


@dataclass
class Extracted:
    entities: dict[EntityKey, str]  # key -> the first name seen
    relations: list[RelationRow]


@lru_cache
def system_prompt() -> str:
    return PROMPT_PATH.read_text("utf-8")


def render_batch(chunks: list[dict]) -> str:
    """Each chunk as `<chunk id="...">text</chunk>`. A closing tag inside the text is broken, so
    the text cannot end its own chunk."""
    return "\n".join(
        f'<chunk id="{chunk["id"]}">{chunk["text"].replace("</chunk", "</ chunk")}</chunk>'
        for chunk in chunks
    )


def check_reply(text: str, chunk_ids: set[str]) -> Extracted:
    """Parse and validate one reply. Raises ValidationError if it is not the expected JSON."""
    reply = Reply.model_validate_json(text)
    entity_adapter, relation_adapter = TypeAdapter(Entity), TypeAdapter(Relation)

    entities: dict[EntityKey, str] = {}
    by_name: dict[str, EntityKey] = {}  # normalized name -> the first entity with it
    for item in reply.entities:
        try:
            entity = entity_adapter.validate_python(item)
        except ValidationError:
            continue
        normalized = normalize(entity.name)
        if normalized is None:
            continue
        key = (entity.kind, normalized)
        entities.setdefault(key, entity.name)
        by_name.setdefault(normalized, key)

    relations: list[RelationRow] = []
    ids = {chunk_id.lower(): chunk_id for chunk_id in chunk_ids}
    for item in reply.relations:
        try:
            relation = relation_adapter.validate_python(item)
        except ValidationError:
            continue
        source = by_name.get(normalize(relation.source) or "")
        target = by_name.get(normalize(relation.target) or "")
        kind = relation_type(relation.type)
        chunk_id = ids.get(relation.chunk_id.strip().lower())
        if source is None or target is None or kind is None or chunk_id is None:
            continue
        relations.append(RelationRow(source, target, kind, chunk_id))
    return Extracted(entities, relations)


async def ask(model: ChatOpenAI, user_message: str, chunk_ids: set[str]) -> Extracted:
    """One batch: ask for JSON, and ask once more if the reply is not valid."""
    messages: list[BaseMessage] = [
        SystemMessage(system_prompt()),
        HumanMessage(user_message),
    ]
    for attempt in range(2):
        response = await model.ainvoke(messages, response_format={"type": "json_object"})
        try:
            return check_reply(response.text, chunk_ids)
        except ValidationError as error:
            if attempt == 1:
                raise ExtractionError(f"the model's reply was not valid JSON: {error}") from error
            log.warning("invalid extraction reply, asking again")
            messages = [*messages, HumanMessage(RETRY_MESSAGE)]
    raise AssertionError("unreachable")


async def extract(
    db: Database,
    document_id: str,
    settings: Settings | None = None,
    model: ChatOpenAI | None = None,
) -> None:
    """Extract entities and relations from the document's chunks, and save them."""
    settings = settings or get_settings()
    async with db.connection() as conn:
        chunks = await fetch_all(
            conn,
            "SELECT id, workspace_id, text FROM chunks WHERE document_id = %s ORDER BY ordinal",
            (document_id,),
        )
    if not chunks:
        return  # no chunks: either an empty document or one that was just deleted
    workspace_id = chunks[0]["workspace_id"]
    model = model or chat_model(settings)

    results: list[Extracted] = []
    for start in range(0, len(chunks), BATCH_SIZE):
        batch = [
            {"id": str(c["id"]), "text": c["text"]} for c in chunks[start : start + BATCH_SIZE]
        ]
        results.append(await ask(model, render_batch(batch), {c["id"] for c in batch}))

    entities: dict[EntityKey, str] = {}
    for result in results:
        for key, name in result.entities.items():
            entities.setdefault(key, name)

    async with db.connection() as conn:
        await conn.execute("DELETE FROM relations WHERE document_id = %s", (document_id,))
        ids: dict[EntityKey, Any] = {}
        for key in sorted(entities):  # one order for every document, so two never deadlock
            kind, normalized = key
            cur = await conn.execute(
                "INSERT INTO entities (workspace_id, kind, name, normalized_name)"
                " VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (workspace_id, kind, normalized_name)"
                " DO UPDATE SET name = entities.name RETURNING id",
                (workspace_id, kind, entities[key], normalized),
            )
            row = await cur.fetchone()
            assert row is not None
            ids[key] = row["id"]
        for result in results:
            for relation in result.relations:
                await conn.execute(
                    "INSERT INTO relations (workspace_id, source_entity_id, target_entity_id,"
                    " type, document_id, chunk_id) VALUES (%s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT DO NOTHING",
                    (
                        workspace_id,
                        ids[relation.source],
                        ids[relation.target],
                        relation.type,
                        document_id,
                        relation.chunk_id,
                    ),
                )
