"""The knowledge graph against TEST_DATABASE_URL.

Entities and relations are saved by the real extraction stage, with the stub LLM scripted to
name the ingested chunk. The Kestrel document says: Mira Patel leads Project Kestrel; Project
Kestrel is funded by Halvorsen Instruments; Tomas Berg reports to Mira Patel.
"""

import shutil
import tempfile
from pathlib import Path

import pytest

from app import extraction, graph_store
from tests.conftest import make_workspace
from tests.test_search import KESTREL, ingest_text, set_status

RELATION_KEYS = [
    "chunk_id",
    "document_id",
    "filename",
    "id",
    "page",
    "source_id",
    "target_id",
    "text",
    "type",
]


@pytest.fixture
def graph_settings(settings):
    folder = Path(tempfile.mkdtemp(prefix="taskmaster-graph-"))
    yield settings.model_copy(update={"upload_dir": folder, "ocr_url": "http://127.0.0.1:8001"})
    shutil.rmtree(folder, ignore_errors=True)


def kestrel_reply(chunk_id: str) -> dict:
    def relation(source, kind, target):
        return {"source": source, "target": target, "type": kind, "chunk_id": chunk_id}

    return {
        "entities": [
            {"name": "Mira Patel", "kind": "person"},
            {"name": "Tomas Berg", "kind": "person"},
            {"name": "Project Kestrel", "kind": "project"},
            {"name": "Halvorsen Instruments", "kind": "organization"},
        ],
        "relations": [
            relation("Mira Patel", "leads", "Project Kestrel"),
            relation("Project Kestrel", "funded_by", "Halvorsen Instruments"),
            relation("Tomas Berg", "reports_to", "Mira Patel"),
        ],
    }


async def kestrel_document(db, settings, stub_llm, workspace_id) -> tuple[str, str]:
    """A ready Kestrel document with its graph extracted. Returns (document_id, chunk_id)."""
    document_id = await ingest_text(db, settings, workspace_id, "project-kestrel.docx", KESTREL)
    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT id FROM chunks WHERE document_id = %s ORDER BY ordinal", (document_id,)
        )
        [chunk] = await cur.fetchall()
    chunk_id = str(chunk["id"])
    stub_llm.set_script([{"when": {"json_mode": True}, "reply": {"json": kestrel_reply(chunk_id)}}])
    await extraction.extract(db, document_id, settings)
    stub_llm.set_script([])
    return document_id, chunk_id


def names(result) -> dict:
    return {e["id"]: e["name"] for e in result["entities"]}


def triples(result) -> list[tuple[str, str, str]]:
    by_id = names(result)
    return [(by_id[r["source_id"]], r["type"], by_id[r["target_id"]]) for r in result["relations"]]


async def test_from_tomas_berg_the_graph_reaches_project_kestrel_in_2_hops(
    db, graph_settings, stub_llm
):
    wid = await make_workspace(db)
    document_id, chunk_id = await kestrel_document(db, graph_settings, stub_llm, wid)

    result = await graph_store.graph(db, wid, "Tomas Berg")

    # Hop 1: Tomas reports to Mira. Hop 2: Mira leads Kestrel. Halvorsen is a third hop away.
    assert triples(result) == [
        ("Tomas Berg", "reports_to", "Mira Patel"),
        ("Mira Patel", "leads", "Project Kestrel"),
    ]
    assert sorted(names(result).values()) == ["Mira Patel", "Project Kestrel", "Tomas Berg"]
    assert sorted(result["entities"][0]) == ["id", "kind", "name"]
    for relation in result["relations"]:
        assert sorted(relation) == RELATION_KEYS
        assert (relation["document_id"], str(relation["chunk_id"])) == (document_id, chunk_id)
        assert (relation["filename"], relation["page"]) == ("project-kestrel.docx", 1)
        assert "Tomas Berg reports to Mira Patel." in relation["text"]


async def test_the_walk_goes_both_ways_and_sorts_by_depth_then_id(db, graph_settings, stub_llm):
    wid = await make_workspace(db)
    await kestrel_document(db, graph_settings, stub_llm, wid)

    result = await graph_store.graph(db, wid, "project kestrel.")

    first_hop, second_hop = result["relations"][:2], result["relations"][2:]
    assert set(triples(result)[:2]) == {
        ("Mira Patel", "leads", "Project Kestrel"),
        ("Project Kestrel", "funded_by", "Halvorsen Instruments"),
    }
    assert triples(result)[2:] == [("Tomas Berg", "reports_to", "Mira Patel")]
    assert [r["id"] for r in first_hop] == sorted(r["id"] for r in first_hop)
    assert len(second_hop) == 1


async def test_a_partial_name_matches_up_to_3_entities_shortest_first(db, graph_settings, stub_llm):
    wid = await make_workspace(db)
    await kestrel_document(db, graph_settings, stub_llm, wid)

    result = await graph_store.graph(db, wid, "Halvorsen")

    assert triples(result)[0] == ("Project Kestrel", "funded_by", "Halvorsen Instruments")
    assert await graph_store.graph(db, wid, "%") == {"entities": [], "relations": []}
    assert await graph_store.graph(db, wid, "Nobody") == {"entities": [], "relations": []}
    assert await graph_store.graph(db, wid, " ... ") == {"entities": [], "relations": []}

    async with db.connection() as conn:
        for name in ["Kestrel Lab", "Kestrel", "Kestrel Field Team", "Kestrel Sensor Group"]:
            await conn.execute(
                "INSERT INTO entities (workspace_id, kind, name, normalized_name)"
                " VALUES (%s, 'concept', %s, lower(%s))",
                (wid, name, name),
            )
    start = await graph_store.graph(db, wid, "estre")

    # No exact match: "Kestrel" (7), "Kestrel Lab" (11), "Project Kestrel" (15) are the 3
    # shortest. They have no relations except Project Kestrel's, whose 2 hops are all 3.
    assert {"Kestrel", "Kestrel Lab", "Project Kestrel"} <= set(names(start).values())
    assert "Kestrel Field Team" not in names(start).values()
    assert len(start["relations"]) == 3


async def test_graph_never_includes_another_workspaces_relations(db, graph_settings, stub_llm):
    mine = await make_workspace(db)
    other = await make_workspace(db)
    my_document, _ = await kestrel_document(db, graph_settings, stub_llm, mine)
    await kestrel_document(db, graph_settings, stub_llm, other)

    result = await graph_store.graph(db, mine, "Tomas Berg")

    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT id FROM relations WHERE workspace_id = %s ORDER BY id", (mine,)
        )
        my_relations = {row["id"] for row in await cur.fetchall()}
        cur = await conn.execute(
            "SELECT id FROM entities WHERE workspace_id = %s ORDER BY id", (mine,)
        )
        my_entities = {row["id"] for row in await cur.fetchall()}
    assert len(result["relations"]) == 2
    assert {r["id"] for r in result["relations"]} <= my_relations
    assert {r["document_id"] for r in result["relations"]} == {my_document}
    assert set(names(result)) <= my_entities


async def test_graph_leaves_out_relations_from_documents_that_are_not_ready(
    db, graph_settings, stub_llm
):
    wid = await make_workspace(db)
    document_id, _ = await kestrel_document(db, graph_settings, stub_llm, wid)
    await set_status(db, document_id, "processing")

    result = await graph_store.graph(db, wid, "Tomas Berg")

    assert result["relations"] == []
    assert list(names(result).values()) == ["Tomas Berg"]


async def test_graph_returns_at_most_50_relations_sorted_by_depth_then_id(
    db, graph_settings, stub_llm
):
    wid = await make_workspace(db)
    _, chunk_id = await kestrel_document(db, graph_settings, stub_llm, wid)
    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT e.id, c.document_id FROM entities e, chunks c"
            " WHERE e.workspace_id = %s AND e.name = 'Tomas Berg' AND c.id = %s",
            (wid, chunk_id),
        )
        tomas = await cur.fetchone()
        assert tomas is not None
        for number in range(60):
            cur = await conn.execute(
                "INSERT INTO entities (workspace_id, kind, name, normalized_name)"
                " VALUES (%s, 'person', %s, %s) RETURNING id",
                (wid, f"Colleague {number}", f"colleague {number}"),
            )
            colleague = (await cur.fetchone())["id"]
            await conn.execute(
                "INSERT INTO relations (workspace_id, source_entity_id, target_entity_id, type,"
                " document_id, chunk_id) VALUES (%s, %s, %s, 'works_with', %s, %s)",
                (wid, tomas["id"], colleague, tomas["document_id"], chunk_id),
            )

    result = await graph_store.graph(db, wid, "Tomas Berg")

    relations = result["relations"]
    assert len(relations) == 50
    # All 61 one-hop relations sort before the 2-hop ones; the first 50 of them by id are kept.
    assert [r["id"] for r in relations] == sorted(r["id"] for r in relations)
    assert all(t[0] == "Tomas Berg" for t in triples(result))
