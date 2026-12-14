import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { after, before, beforeEach, describe, it } from "node:test";
import type { FastifyInstance } from "fastify";
import pg from "pg";
import { headers, makeApp, makeUploadDir, testDatabaseUrl } from "./helpers.ts";

const RUN_KEYS = ["finished_at", "git_sha", "id", "judge_model", "layers", "model", "started_at"];
const RESULT_KEYS = ["case_id", "details", "eval_run_id", "id", "layer", "passed", "score"];
const MISSING_ID = "00000000-0000-7000-8000-000000000000";

interface Case {
  case_id: string;
  layer: string;
  passed: boolean;
  score?: number | null;
  details?: Record<string, unknown>;
}

// `resetDb()` keeps the `eval_*` tables, so these tests empty them themselves.
describe("evals", () => {
  let app: FastifyInstance;
  let uploadDir: string;
  let client: pg.Client;

  before(async () => {
    uploadDir = await makeUploadDir();
    app = await makeApp(uploadDir);
    client = new pg.Client({ connectionString: testDatabaseUrl() });
    await client.connect();
  });

  after(async () => {
    await client.query("DELETE FROM eval_runs");
    await client.end();
    await app.close();
    await fs.rm(uploadDir, { recursive: true, force: true });
  });

  beforeEach(async () => {
    await client.query("DELETE FROM eval_runs");
  });

  /** Eval runs are written by `yarn evals`; tests insert the rows directly. */
  async function insertRun(model: string, startedAt: string, cases: Case[]): Promise<string> {
    const { rows } = await client.query<{ id: string }>(
      `INSERT INTO eval_runs (model, judge_model, git_sha, started_at, finished_at)
       VALUES ($1, 'judge', 'abc123', $2, $2::timestamptz + interval '1 minute') RETURNING id`,
      [model, startedAt],
    );
    const id = rows[0]!.id;
    for (const c of cases) {
      await client.query(
        `INSERT INTO eval_results (eval_run_id, case_id, layer, passed, score, details)
         VALUES ($1, $2, $3, $4, $5, $6)`,
        [id, c.case_id, c.layer, c.passed, c.score ?? null, JSON.stringify(c.details ?? {})],
      );
    }
    return id;
  }

  function get(url: string) {
    return app.inject({ method: "GET", url, headers: headers() });
  }

  it("lists no runs when there are none", async () => {
    const res = await get("/evals/runs");
    assert.equal(res.statusCode, 200);
    assert.deepEqual(res.json(), []);
  });

  it("lists runs newest first, with passed, total and skipped per layer", async () => {
    const older = await insertRun("stub", "2026-12-01T10:00:00Z", [
      { case_id: "ocr-1", layer: "ocr", passed: true, score: 0.99 },
      { case_id: "ocr-2", layer: "ocr", passed: false, score: 0.5 },
      { case_id: "graph-1", layer: "graph", passed: false, details: { skipped: true } },
      { case_id: "graph-2", layer: "graph", passed: false, details: { skipped: true } },
      { case_id: "agent-1", layer: "agent", passed: true },
    ]);
    const newer = await insertRun("openai/gpt-oss-120b", "2026-12-02T10:00:00Z", [
      { case_id: "answer-1", layer: "answer", passed: true, score: 5 },
      { case_id: "answer-2", layer: "answer", passed: false, score: 2, details: { skipped: false } },
    ]);
    const empty = await insertRun("empty", "2026-11-30T10:00:00Z", []);

    const res = await get("/evals/runs");
    assert.equal(res.statusCode, 200);
    const runs = res.json();
    assert.deepEqual(
      runs.map((r: { id: string }) => r.id),
      [newer, older, empty],
    );
    for (const run of runs) assert.deepEqual(Object.keys(run).sort(), RUN_KEYS);

    assert.equal(runs[1].model, "stub");
    assert.equal(runs[1].judge_model, "judge");
    assert.equal(runs[1].git_sha, "abc123");
    assert.equal(runs[1].started_at, "2026-12-01T10:00:00.000Z");
    assert.equal(runs[1].finished_at, "2026-12-01T10:01:00.000Z");
    assert.deepEqual(runs[1].layers, {
      ocr: { passed: 1, total: 2, skipped: 0 },
      graph: { passed: 0, total: 2, skipped: 2 },
      agent: { passed: 1, total: 1, skipped: 0 },
    });
    assert.deepEqual(runs[0].layers, { answer: { passed: 1, total: 2, skipped: 0 } });
    assert.deepEqual(runs[2].layers, {});
  });

  it("returns a run's results ordered by case_id", async () => {
    const id = await insertRun("stub", "2026-12-01T10:00:00Z", [
      { case_id: "retrieval-1", layer: "retrieval", passed: true, score: 0.5, details: { rank: 2 } },
      { case_id: "agent-2", layer: "agent", passed: false, details: { checks: [{ check: "x", passed: false }] } },
      { case_id: "agent-1", layer: "agent", passed: true },
    ]);
    const other = await insertRun("other", "2026-12-02T10:00:00Z", [{ case_id: "ocr-1", layer: "ocr", passed: true }]);

    const res = await get(`/evals/runs/${id}/results`);
    assert.equal(res.statusCode, 200);
    const results = res.json();
    assert.deepEqual(
      results.map((r: { case_id: string }) => r.case_id),
      ["agent-1", "agent-2", "retrieval-1"],
    );
    for (const result of results) {
      assert.deepEqual(Object.keys(result).sort(), RESULT_KEYS);
      assert.equal(result.eval_run_id, id);
    }
    assert.equal(results[0].score, null);
    assert.deepEqual(results[0].details, {});
    assert.deepEqual(results[1].details, { checks: [{ check: "x", passed: false }] });
    assert.equal(results[2].passed, true);
    assert.equal(results[2].score, 0.5);
    assert.equal(results[2].layer, "retrieval");

    const others = await get(`/evals/runs/${other}/results`);
    assert.deepEqual(
      others.json().map((r: { case_id: string }) => r.case_id),
      ["ocr-1"],
    );
  });

  it("returns 404 for a missing or malformed run ID", async () => {
    for (const id of [MISSING_ID, "not-a-uuid"]) {
      const res = await get(`/evals/runs/${id}/results`);
      assert.equal(res.statusCode, 404);
      assert.deepEqual(res.json(), { error: "not_found", message: "Eval run not found" });
    }
  });

  it("is covered by the security hook", async () => {
    const res = await app.inject({ method: "GET", url: "/evals/runs", headers: { host: "evil.example:3001" } });
    assert.equal(res.statusCode, 403);
    assert.equal(res.json().error, "forbidden_host");
  });
});
