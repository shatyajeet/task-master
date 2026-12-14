import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { after, before, beforeEach, describe, it } from "node:test";
import type { FastifyInstance } from "fastify";
import pg from "pg";
import { headers, makeApp, makeUploadDir, resetDb, testDatabaseUrl } from "./helpers.ts";

const SUMMARY_KEYS = ["created_at", "id", "run_id", "thread_id", "title", "updated_at", "workspace_id"];
const FULL_KEYS = [...SUMMARY_KEYS, "content"].sort();
const MISSING_ID = "00000000-0000-7000-8000-000000000000";

describe("artifacts", () => {
  let app: FastifyInstance;
  let uploadDir: string;
  let client: pg.Client;
  let keyCount = 0;

  before(async () => {
    uploadDir = await makeUploadDir();
    app = await makeApp(uploadDir);
    client = new pg.Client({ connectionString: testDatabaseUrl() });
    await client.connect();
  });

  after(async () => {
    await client.end();
    await app.close();
    await fs.rm(uploadDir, { recursive: true, force: true });
  });

  beforeEach(async () => {
    await resetDb();
  });

  async function createWorkspace(name = "W"): Promise<string> {
    const res = await app.inject({ method: "POST", url: "/workspaces", headers: headers(), payload: { name } });
    return res.json().id;
  }

  /** Artifacts are made by the agent's `save_artifact`; tests insert the row directly. */
  async function insertArtifact(wid: string, title: string, content: string): Promise<string> {
    keyCount += 1;
    const { rows } = await client.query<{ id: string }>(
      "INSERT INTO artifacts (workspace_id, source_key, title, content) VALUES ($1, $2, $3, $4) RETURNING id",
      [wid, `test-key-${keyCount}`, title, content],
    );
    return rows[0]!.id;
  }

  function get(url: string) {
    return app.inject({ method: "GET", url, headers: headers() });
  }

  it("lists, gets, renames and deletes artifacts, scoped to the workspace", async () => {
    const wid = await createWorkspace("A");
    const other = await createWorkspace("B");
    const first = await insertArtifact(wid, "First", "# One");
    const second = await insertArtifact(wid, "Second", "# Two");
    const foreign = await insertArtifact(other, "Foreign", "# Elsewhere");

    // The list is newest first and leaves out content.
    const list = await get(`/workspaces/${wid}/artifacts`);
    assert.equal(list.statusCode, 200);
    const items = list.json();
    assert.deepEqual(
      items.map((a: { id: string }) => a.id),
      [second, first],
    );
    for (const item of items) assert.deepEqual(Object.keys(item).sort(), SUMMARY_KEYS);
    assert.equal(items[0].workspace_id, wid);
    assert.equal(items[0].thread_id, null);
    assert.equal(items[0].run_id, null);

    // Get includes content, as JSON.
    const one = await get(`/workspaces/${wid}/artifacts/${first}`);
    assert.equal(one.statusCode, 200);
    assert.match(one.headers["content-type"] as string, /^application\/json/);
    assert.deepEqual(Object.keys(one.json()).sort(), FULL_KEYS);
    assert.equal(one.json().content, "# One");
    assert.equal(one.json().title, "First");

    // Another workspace's artifact is 404 on every route.
    for (const url of [`/workspaces/${wid}/artifacts/${foreign}`, `/workspaces/${wid}/artifacts/${foreign}/download`]) {
      const res = await get(url);
      assert.equal(res.statusCode, 404, url);
      assert.equal(res.json().error, "not_found");
    }
    const foreignRename = await app.inject({
      method: "PATCH",
      url: `/workspaces/${wid}/artifacts/${foreign}`,
      headers: headers(),
      payload: { title: "Taken" },
    });
    assert.equal(foreignRename.statusCode, 404);
    const foreignDelete = await app.inject({
      method: "DELETE",
      url: `/workspaces/${wid}/artifacts/${foreign}`,
      headers: headers(),
    });
    assert.equal(foreignDelete.statusCode, 404);
    const untouched = await get(`/workspaces/${other}/artifacts/${foreign}`);
    assert.equal(untouched.json().title, "Foreign");

    // Rename returns the whole artifact.
    const renamed = await app.inject({
      method: "PATCH",
      url: `/workspaces/${wid}/artifacts/${first}`,
      headers: headers(),
      payload: { title: "Renamed" },
    });
    assert.equal(renamed.statusCode, 200);
    assert.deepEqual(Object.keys(renamed.json()).sort(), FULL_KEYS);
    assert.equal(renamed.json().title, "Renamed");
    assert.equal(renamed.json().content, "# One");
    assert.ok(new Date(renamed.json().updated_at) >= new Date(one.json().updated_at));

    const deleted = await app.inject({ method: "DELETE", url: `/workspaces/${wid}/artifacts/${first}`, headers: headers() });
    assert.equal(deleted.statusCode, 204);
    assert.equal(deleted.body, "");
    assert.equal((await get(`/workspaces/${wid}/artifacts/${first}`)).statusCode, 404);
    const again = await app.inject({ method: "DELETE", url: `/workspaces/${wid}/artifacts/${first}`, headers: headers() });
    assert.equal(again.statusCode, 404);

    const left = await get(`/workspaces/${wid}/artifacts`);
    assert.deepEqual(
      left.json().map((a: { id: string }) => a.id),
      [second],
    );
    const otherList = await get(`/workspaces/${other}/artifacts`);
    assert.deepEqual(
      otherList.json().map((a: { id: string }) => a.id),
      [foreign],
    );
  });

  it("downloads <script> content as a plain-text attachment with nosniff", async () => {
    const wid = await createWorkspace();
    const content = "<script>alert(1)</script>";
    const id = await insertArtifact(wid, "Report", content);

    const res = await get(`/workspaces/${wid}/artifacts/${id}/download`);
    assert.equal(res.statusCode, 200);
    assert.equal(res.headers["content-type"], "text/plain; charset=utf-8");
    assert.equal(res.headers["x-content-type-options"], "nosniff");
    assert.equal(res.headers["content-disposition"], `attachment; filename="Report.md"; filename*=UTF-8''Report.md`);
    assert.equal(res.body, content);

    // The get route carries the same content inside JSON, never as HTML.
    const json = await get(`/workspaces/${wid}/artifacts/${id}`);
    assert.match(json.headers["content-type"] as string, /^application\/json/);
    assert.equal(json.json().content, content);
  });

  it('makes a safe filename from a title with "/\\:*?', async () => {
    const wid = await createWorkspace();
    const title = 'a"b/c\\d:e*f?g';
    const id = await insertArtifact(wid, title, "x");

    const res = await get(`/workspaces/${wid}/artifacts/${id}/download`);
    assert.equal(res.statusCode, 200);
    const disposition = res.headers["content-disposition"] as string;
    assert.equal(
      disposition,
      `attachment; filename="a_b_c_d_e_f_g.md"; filename*=UTF-8''a%22b%2Fc%5Cd%3Ae%2Af%3Fg.md`,
    );
    // The quoted filename holds only the allowed characters.
    const quoted = /filename="([^"]*)"/.exec(disposition)![1]!;
    assert.match(quoted, /^[A-Za-z0-9 ._-]+$/);
  });

  it("cuts the safe filename to 100 characters and encodes non-ASCII titles", async () => {
    const wid = await createWorkspace();
    const long = await insertArtifact(wid, "x".repeat(150), "x");
    const longRes = await get(`/workspaces/${wid}/artifacts/${long}/download`);
    assert.match(longRes.headers["content-disposition"] as string, new RegExp(`filename="${"x".repeat(100)}\\.md"`));

    const unicode = await insertArtifact(wid, "Café 🙂 (v2)\r\nX", "x");
    const res = await get(`/workspaces/${wid}/artifacts/${unicode}/download`);
    assert.equal(
      res.headers["content-disposition"],
      `attachment; filename="Caf_ _ _v2___X.md"; filename*=UTF-8''Caf%C3%A9%20%F0%9F%99%82%20%28v2%29%0D%0AX.md`,
    );
  });

  it("validates the rename body", async () => {
    const wid = await createWorkspace();
    const id = await insertArtifact(wid, "T", "x");
    for (const payload of [{}, { title: "" }, { title: null }, { title: "x".repeat(201) }]) {
      const res = await app.inject({
        method: "PATCH",
        url: `/workspaces/${wid}/artifacts/${id}`,
        headers: headers(),
        payload,
      });
      assert.equal(res.statusCode, 400, JSON.stringify(payload));
      assert.equal(res.json().error, "validation");
    }
    assert.equal((await get(`/workspaces/${wid}/artifacts/${id}`)).json().title, "T");
  });

  it("returns 404 for missing or malformed IDs", async () => {
    const wid = await createWorkspace();
    const urls = [
      `/workspaces/${MISSING_ID}/artifacts`,
      `/workspaces/not-a-uuid/artifacts`,
      `/workspaces/${wid}/artifacts/${MISSING_ID}`,
      `/workspaces/${wid}/artifacts/not-a-uuid`,
      `/workspaces/${wid}/artifacts/${MISSING_ID}/download`,
      `/workspaces/${wid}/artifacts/not-a-uuid/download`,
    ];
    for (const url of urls) {
      const res = await get(url);
      assert.equal(res.statusCode, 404, url);
      assert.equal(res.json().error, "not_found");
    }
    const empty = await get(`/workspaces/${wid}/artifacts`);
    assert.equal(empty.statusCode, 200);
    assert.deepEqual(empty.json(), []);
  });
});
