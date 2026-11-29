import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs/promises";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { after, before, beforeEach, describe, it } from "node:test";
import type { FastifyInstance } from "fastify";
import pg from "pg";
import { headers, makeApp, makeUploadDir, resetDb, testDatabaseUrl } from "./helpers.ts";

const DOCUMENT_KEYS = [
  "created_at",
  "error",
  "extension",
  "filename",
  "id",
  "page_count",
  "size_bytes",
  "status",
  "updated_at",
  "workspace_id",
];
const MISSING_ID = "00000000-0000-7000-8000-000000000000";
const HANDBOOK = path.resolve(import.meta.dirname, "../../../evals/documents/handbook.md");

/** A multipart/form-data body with one field. */
function multipartBody(fieldName: string, filename: string, content: Buffer) {
  const boundary = `----taskmaster${crypto.randomBytes(8).toString("hex")}`;
  const head = `--${boundary}\r\nContent-Disposition: form-data; name="${fieldName}"; filename="${filename}"\r\nContent-Type: application/octet-stream\r\n\r\n`;
  const tail = `\r\n--${boundary}--\r\n`;
  return {
    payload: Buffer.concat([Buffer.from(head), content, Buffer.from(tail)]),
    contentType: `multipart/form-data; boundary=${boundary}`,
  };
}

async function listDir(dir: string): Promise<string[]> {
  return (await fs.readdir(dir, { recursive: true })).sort();
}

describe("documents", () => {
  let app: FastifyInstance;
  let uploadDir: string;
  let db: pg.Client;
  let wid: string;

  before(async () => {
    uploadDir = await makeUploadDir();
    app = await makeApp(uploadDir);
    db = new pg.Client({ connectionString: testDatabaseUrl() });
    await db.connect();
  });

  after(async () => {
    await db.end();
    await app.close();
    await fs.rm(uploadDir, { recursive: true, force: true });
  });

  beforeEach(async () => {
    await resetDb();
    await fs.rm(uploadDir, { recursive: true, force: true });
    await fs.mkdir(uploadDir, { recursive: true });
    const created = await app.inject({ method: "POST", url: "/workspaces", headers: headers(), payload: { name: "W" } });
    wid = created.json().id;
  });

  function upload(filename: string, content: Buffer, workspaceId = wid, fieldName = "file") {
    const { payload, contentType } = multipartBody(fieldName, filename, content);
    return app.inject({
      method: "POST",
      url: `/workspaces/${workspaceId}/documents`,
      headers: headers({ "content-type": contentType }),
      payload,
    });
  }

  async function count(table: string): Promise<number> {
    const { rows } = await db.query<{ n: string }>(`SELECT count(*) AS n FROM ${table}`);
    return Number(rows[0]!.n);
  }

  it("uploads handbook.md: queued document, one ingest job, the file on disk with the same hash", async () => {
    const content = await fs.readFile(HANDBOOK);
    const response = await upload("handbook.md", content);
    assert.equal(response.statusCode, 201);
    const document = response.json();
    assert.deepEqual(Object.keys(document).sort(), DOCUMENT_KEYS);
    assert.equal(document.workspace_id, wid);
    assert.equal(document.filename, "handbook.md");
    assert.equal(document.extension, "md");
    assert.equal(document.size_bytes, content.length);
    assert.equal(document.status, "queued");
    assert.equal(document.error, null);
    assert.equal(document.page_count, null);

    const jobs = await db.query("SELECT kind, payload, status, workspace_id FROM jobs");
    assert.equal(jobs.rowCount, 1);
    assert.equal(jobs.rows[0].kind, "ingest");
    assert.deepEqual(jobs.rows[0].payload, { document_id: document.id });
    assert.equal(jobs.rows[0].status, "queued");
    assert.equal(jobs.rows[0].workspace_id, wid);

    const stored = await db.query("SELECT sha256 FROM documents WHERE id = $1", [document.id]);
    const onDisk = await fs.readFile(path.join(uploadDir, wid, `${document.id}.md`));
    assert.ok(onDisk.equals(content));
    assert.equal(stored.rows[0].sha256, crypto.createHash("sha256").update(content).digest("hex"));
    assert.deepEqual(await listDir(path.join(uploadDir, wid)), [`${document.id}.md`]);
  });

  it("lists documents newest first and gets one by ID", async () => {
    const a = (await upload("a.txt", Buffer.from("a"))).json();
    const b = (await upload("B.PDF", Buffer.from("b"))).json();
    assert.equal(b.extension, "pdf");

    const list = await app.inject({ method: "GET", url: `/workspaces/${wid}/documents`, headers: headers() });
    assert.equal(list.statusCode, 200);
    assert.deepEqual(
      list.json().map((d: { id: string }) => d.id),
      [b.id, a.id],
    );
    const one = await app.inject({ method: "GET", url: `/workspaces/${wid}/documents/${a.id}`, headers: headers() });
    assert.deepEqual(one.json(), a);

    const missing = await app.inject({ method: "GET", url: `/workspaces/${wid}/documents/${MISSING_ID}`, headers: headers() });
    assert.equal(missing.statusCode, 404);
    assert.deepEqual(Object.keys(missing.json()).sort(), ["error", "message"]);
  });

  it("keeps only the base name of a client-supplied path", async () => {
    const response = await upload("..\\..\\evil/notes.txt", Buffer.from("hello"));
    assert.equal(response.statusCode, 201);
    assert.equal(response.json().filename, "notes.txt");
    assert.deepEqual(await listDir(uploadDir), [wid, path.join(wid, `${response.json().id}.txt`)]);
  });

  it("returns 415 for an .exe and leaves nothing on disk or in the database", async () => {
    const response = await upload("virus.exe", Buffer.from("MZ"));
    assert.equal(response.statusCode, 415);
    assert.deepEqual(response.json().error, "unsupported_type");
    const none = await upload("README", Buffer.from("no extension"));
    assert.equal(none.statusCode, 415);

    assert.equal(await count("documents"), 0);
    assert.equal(await count("jobs"), 0);
    const left = await listDir(uploadDir);
    assert.ok(left.every((name) => name === wid), `unexpected files: ${left.join(", ")}`);
  });

  it("returns 413 for a 26214401-byte file, and accepts one of exactly 26214400 bytes", async () => {
    const tooBig = await upload("big.txt", Buffer.alloc(26214401, 97));
    assert.equal(tooBig.statusCode, 413);
    assert.equal(tooBig.json().error, "too_large");
    assert.equal(await count("documents"), 0);
    assert.equal(await count("jobs"), 0);
    assert.deepEqual(await listDir(path.join(uploadDir, wid)), []);

    const exact = await upload("exact.txt", Buffer.alloc(26214400, 97));
    assert.equal(exact.statusCode, 201);
    assert.equal(exact.json().size_bytes, 26214400);
  });

  it("returns 400 for an empty file, a wrong field name, a non-multipart body, and 404 for a missing workspace", async () => {
    assert.equal((await upload("empty.txt", Buffer.alloc(0))).statusCode, 400);
    assert.equal((await upload("a.txt", Buffer.from("a"), wid, "other")).statusCode, 400);
    const json = await app.inject({
      method: "POST",
      url: `/workspaces/${wid}/documents`,
      headers: headers(),
      payload: { file: "x" },
    });
    assert.equal(json.statusCode, 400);
    assert.equal((await upload("a.txt", Buffer.from("a"), MISSING_ID)).statusCode, 404);
    assert.equal((await upload("a.txt", Buffer.from("a"), "not-a-uuid")).statusCode, 404);
    assert.equal(await count("documents"), 0);
    assert.deepEqual(await listDir(path.join(uploadDir, wid)), []);
  });

  it("rolls back and removes the temporary file when the database insert fails", async () => {
    await db.query(`ALTER TABLE jobs ADD CONSTRAINT test_no_jobs CHECK (false)`);
    try {
      const response = await upload("a.txt", Buffer.from("a"));
      assert.equal(response.statusCode, 500);
      assert.equal(response.json().error, "internal");
    } finally {
      await db.query(`ALTER TABLE jobs DROP CONSTRAINT test_no_jobs`);
    }
    assert.equal(await count("documents"), 0);
    assert.deepEqual(await listDir(path.join(uploadDir, wid)), []);
  });

  it("deletes a document with its pages, chunks, relations, orphaned entities and file", async () => {
    const document = (await upload("a.txt", Buffer.from("alpha beta"))).json();
    const other = (await upload("b.txt", Buffer.from("gamma delta"))).json();
    const zeros = `[${new Array(384).fill(0).join(",")}]`;

    const chunk = async (documentId: string, ordinal: number) =>
      (
        await db.query<{ id: string }>(
          "INSERT INTO chunks (workspace_id, document_id, page, ordinal, text, embedding) VALUES ($1, $2, 1, $3, 't', $4) RETURNING id",
          [wid, documentId, ordinal, zeros],
        )
      ).rows[0]!.id;
    const entity = async (name: string) =>
      (
        await db.query<{ id: string }>(
          "INSERT INTO entities (workspace_id, kind, name, normalized_name) VALUES ($1, 'person', $2, $2) RETURNING id",
          [wid, name],
        )
      ).rows[0]!.id;
    const relation = (source: string, target: string, documentId: string, chunkId: string) =>
      db.query(
        "INSERT INTO relations (workspace_id, source_entity_id, target_entity_id, type, document_id, chunk_id) VALUES ($1, $2, $3, 'knows', $4, $5)",
        [wid, source, target, documentId, chunkId],
      );

    for (const id of [document.id, other.id]) {
      await db.query("INSERT INTO document_pages (workspace_id, document_id, page, text) VALUES ($1, $2, 1, 't')", [wid, id]);
    }
    const chunkA = await chunk(document.id, 0);
    const chunkB = await chunk(other.id, 0);
    const ann = await entity("Ann");
    const bob = await entity("Bob");
    const cy = await entity("Cy");
    const dee = await entity("Dee");
    await entity("Orphan"); // in no relation at all
    await relation(ann, bob, document.id, chunkA); // both entities lose their only relation
    await relation(bob, cy, document.id, chunkA); // Cy is also in a relation of the other document
    await relation(cy, dee, other.id, chunkB);

    const response = await app.inject({
      method: "DELETE",
      url: `/workspaces/${wid}/documents/${document.id}`,
      headers: headers(),
    });
    assert.equal(response.statusCode, 204);

    const gone = async (table: string) =>
      Number((await db.query(`SELECT count(*) AS n FROM ${table} WHERE document_id = $1`, [document.id])).rows[0].n);
    assert.equal(await gone("document_pages"), 0);
    assert.equal(await gone("chunks"), 0);
    assert.equal(await gone("relations"), 0);
    assert.equal((await db.query("SELECT 1 FROM documents WHERE id = $1", [document.id])).rowCount, 0);
    const names = (await db.query<{ name: string }>("SELECT name FROM entities ORDER BY name")).rows.map((r) => r.name);
    assert.deepEqual(names, ["Cy", "Dee"]);
    assert.deepEqual(await listDir(path.join(uploadDir, wid)), [`${other.id}.txt`]);

    // The other document is untouched.
    assert.equal(await count("document_pages"), 1);
    assert.equal(await count("chunks"), 1);
    assert.equal(await count("relations"), 1);

    const again = await app.inject({
      method: "DELETE",
      url: `/workspaces/${wid}/documents/${document.id}`,
      headers: headers(),
    });
    assert.equal(again.statusCode, 404);
  });

  it("does not delete a document through another workspace", async () => {
    const document = (await upload("a.txt", Buffer.from("a"))).json();
    const second = (
      await app.inject({ method: "POST", url: "/workspaces", headers: headers(), payload: { name: "Other" } })
    ).json().id;
    const response = await app.inject({
      method: "DELETE",
      url: `/workspaces/${second}/documents/${document.id}`,
      headers: headers(),
    });
    assert.equal(response.statusCode, 404);
    assert.equal(await count("documents"), 1);
    assert.deepEqual(await listDir(path.join(uploadDir, wid)), [`${document.id}.txt`]);
  });

  it("sends one LISTEN jobs notification per upload", async () => {
    const listener = new pg.Client({ connectionString: testDatabaseUrl() });
    await listener.connect();
    let received = 0;
    listener.on("notification", (message) => {
      if (message.channel === "jobs") received += 1;
    });
    try {
      await listener.query("LISTEN jobs");
      assert.equal((await upload("a.txt", Buffer.from("a"))).statusCode, 201);
      await sleep(300);
      assert.equal(received, 1);
      assert.equal((await upload("b.txt", Buffer.from("b"))).statusCode, 201);
      await sleep(300);
      assert.equal(received, 2);
    } finally {
      await listener.end();
    }
  });
});
