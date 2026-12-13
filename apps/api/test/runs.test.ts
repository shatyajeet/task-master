import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { after, before, beforeEach, describe, it } from "node:test";
import type { FastifyInstance } from "fastify";
import pg from "pg";
import { headers, makeApp, makeUploadDir, resetDb, testDatabaseUrl } from "./helpers.ts";

const RUN_KEYS = [
  "approval_decision",
  "approval_requested_at",
  "cancel_requested_at",
  "created_at",
  "error",
  "finished_at",
  "id",
  "llm_calls",
  "running_ms",
  "status",
  "thread_id",
  "updated_at",
  "workspace_id",
];
const MISSING_ID = "00000000-0000-7000-8000-000000000000";

describe("runs", () => {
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
    await client.end();
    await app.close();
    await fs.rm(uploadDir, { recursive: true, force: true });
  });

  beforeEach(async () => {
    await resetDb();
  });

  async function createThread(): Promise<{ wid: string; tid: string }> {
    const ws = await app.inject({ method: "POST", url: "/workspaces", headers: headers(), payload: { name: "W" } });
    const wid = ws.json().id as string;
    const th = await app.inject({ method: "POST", url: `/workspaces/${wid}/threads`, headers: headers(), payload: {} });
    return { wid, tid: th.json().id as string };
  }

  function startRun(wid: string, tid: string, message: unknown = "Hello") {
    return app.inject({
      method: "POST",
      url: `/workspaces/${wid}/threads/${tid}/runs`,
      headers: headers(),
      payload: { message } as object,
    });
  }

  function cancel(wid: string, rid: string) {
    return app.inject({ method: "POST", url: `/workspaces/${wid}/runs/${rid}/cancel`, headers: headers() });
  }

  function approve(wid: string, rid: string, approveIt: unknown = true) {
    return app.inject({
      method: "POST",
      url: `/workspaces/${wid}/runs/${rid}/approval`,
      headers: headers(),
      payload: { approve: approveIt } as object,
    });
  }

  async function setStatus(rid: string, status: string): Promise<void> {
    await client.query("UPDATE runs SET status = $2 WHERE id = $1", [rid, status]);
  }

  async function events(rid: string): Promise<{ seq: number; type: string; data: unknown }[]> {
    const { rows } = await client.query("SELECT seq, type, data FROM run_events WHERE run_id = $1 ORDER BY seq", [rid]);
    return rows;
  }

  async function jobs(kind: string): Promise<{ payload: { run_id: string }; workspace_id: string }[]> {
    const { rows } = await client.query("SELECT payload, workspace_id FROM jobs WHERE kind = $1 ORDER BY id", [kind]);
    return rows;
  }

  it("starts a run: run, user message and run job in one go", async () => {
    const { wid, tid } = await createThread();
    const res = await startRun(wid, tid, "What is in the handbook?");
    assert.equal(res.statusCode, 201);
    const run = res.json();
    assert.deepEqual(Object.keys(run).sort(), RUN_KEYS);
    assert.equal(run.status, "queued");
    assert.equal(run.thread_id, tid);
    assert.equal(run.workspace_id, wid);
    assert.equal(run.running_ms, 0);

    const messages = await app.inject({ method: "GET", url: `/workspaces/${wid}/threads/${tid}/messages`, headers: headers() });
    const [message] = messages.json();
    assert.equal(messages.json().length, 1);
    assert.equal(message.role, "user");
    assert.equal(message.content, "What is in the handbook?");
    assert.equal(message.run_id, run.id);

    assert.deepEqual(await jobs("run"), [{ payload: { run_id: run.id }, workspace_id: wid }]);

    const got = await app.inject({ method: "GET", url: `/workspaces/${wid}/runs/${run.id}`, headers: headers() });
    assert.equal(got.statusCode, 200);
    assert.deepEqual(got.json(), run);
  });

  it("test 1: a second run while one is queued or awaiting approval returns 409 with run_id", async () => {
    const { wid, tid } = await createThread();
    const first = (await startRun(wid, tid)).json();

    const second = await startRun(wid, tid, "Again");
    assert.equal(second.statusCode, 409);
    assert.deepEqual(second.json(), {
      error: "active_run",
      message: "The thread already has an active run",
      run_id: first.id,
    });

    await setStatus(first.id, "awaiting_approval");
    const third = await startRun(wid, tid, "Again");
    assert.equal(third.statusCode, 409);
    assert.equal(third.json().run_id, first.id);

    // Nothing from the refused requests was kept.
    const { rows } = await client.query("SELECT count(*)::int AS n FROM messages");
    assert.equal(rows[0].n, 1);
    assert.equal((await jobs("run")).length, 1);

    // Once the run finishes, the thread takes a new one.
    await setStatus(first.id, "done");
    assert.equal((await startRun(wid, tid, "Next")).statusCode, 201);
  });

  it("reports the active run of a thread, or null", async () => {
    const { wid, tid } = await createThread();
    const url = `/workspaces/${wid}/threads/${tid}/runs/active`;
    const none = await app.inject({ method: "GET", url, headers: headers() });
    assert.equal(none.statusCode, 200);
    assert.equal(none.json(), null);

    const run = (await startRun(wid, tid)).json();
    const active = await app.inject({ method: "GET", url, headers: headers() });
    assert.deepEqual(active.json(), run);

    await setStatus(run.id, "failed");
    assert.equal((await app.inject({ method: "GET", url, headers: headers() })).json(), null);
  });

  it("validates the message and finds the thread", async () => {
    const { wid, tid } = await createThread();
    for (const message of ["", "x".repeat(20001), null]) {
      const res = await startRun(wid, tid, message);
      assert.equal(res.statusCode, 400, `message ${JSON.stringify(message)?.slice(0, 20)}`);
    }
    assert.equal((await startRun(wid, tid, "x".repeat(20000))).statusCode, 201);

    const other = await createThread();
    assert.equal((await startRun(wid, other.tid)).statusCode, 404);
    assert.equal((await startRun(wid, MISSING_ID)).statusCode, 404);
    assert.equal((await startRun(wid, "not-a-uuid")).statusCode, 404);
    const active = await app.inject({
      method: "GET",
      url: `/workspaces/${wid}/threads/${MISSING_ID}/runs/active`,
      headers: headers(),
    });
    assert.equal(active.statusCode, 404);
  });

  it("returns 404 for a run in another workspace or a missing run", async () => {
    const a = await createThread();
    const b = await createThread();
    const run = (await startRun(a.wid, a.tid)).json();
    for (const url of [
      `/workspaces/${b.wid}/runs/${run.id}`,
      `/workspaces/${a.wid}/runs/${MISSING_ID}`,
      `/workspaces/${a.wid}/runs/nope`,
    ]) {
      assert.equal((await app.inject({ method: "GET", url, headers: headers() })).statusCode, 404, url);
    }
    assert.equal((await cancel(b.wid, run.id)).statusCode, 404);
    assert.equal((await approve(b.wid, run.id)).statusCode, 404);
    assert.equal((await cancel(a.wid, MISSING_ID)).statusCode, 404);
    assert.equal((await approve(a.wid, MISSING_ID)).statusCode, 404);
    // Nothing changed in the other workspace's run.
    assert.equal((await events(run.id)).length, 0);
  });

  it("test 2: cancelling a queued run returns cancelled and writes one cancelled event", async () => {
    const { wid, tid } = await createThread();
    const run = (await startRun(wid, tid)).json();

    const res = await cancel(wid, run.id);
    assert.equal(res.statusCode, 200);
    const body = res.json();
    assert.equal(body.status, "cancelled");
    assert.ok(body.finished_at);
    assert.ok(body.cancel_requested_at);
    assert.deepEqual(await events(run.id), [{ seq: 1, type: "cancelled", data: {} }]);

    // It is finished now: cancelling again is refused, and writes nothing.
    const again = await cancel(wid, run.id);
    assert.equal(again.statusCode, 409);
    assert.equal(again.json().error, "invalid_state");
    assert.equal((await events(run.id)).length, 1);
  });

  it("cancelling a run awaiting approval cancels it, after the events already written", async () => {
    const { wid, tid } = await createThread();
    const run = (await startRun(wid, tid)).json();
    await setStatus(run.id, "awaiting_approval");
    await client.query(
      `INSERT INTO run_events (workspace_id, run_id, seq, type, data) VALUES
       ($1, $2, 1, 'text', '{"delta":"hi"}'), ($1, $2, 2, 'approval_required', '{"tool_calls":[]}')`,
      [wid, run.id],
    );

    const res = await cancel(wid, run.id);
    assert.equal(res.statusCode, 200);
    assert.equal(res.json().status, "cancelled");
    const rows = await events(run.id);
    assert.deepEqual(rows.at(-1), { seq: 3, type: "cancelled", data: {} });
  });

  it("test 3: cancelling a running run only sets the flag", async () => {
    const { wid, tid } = await createThread();
    const run = (await startRun(wid, tid)).json();
    await setStatus(run.id, "running");

    const res = await cancel(wid, run.id);
    assert.equal(res.statusCode, 200);
    const body = res.json();
    assert.equal(body.status, "running");
    assert.ok(body.cancel_requested_at);
    assert.equal(body.finished_at, null);
    assert.deepEqual(await events(run.id), []);
  });

  it("test 4: cancelling a finished run returns 409", async () => {
    const { wid, tid } = await createThread();
    const run = (await startRun(wid, tid)).json();
    for (const status of ["done", "failed", "cancelled", "expired"]) {
      await setStatus(run.id, status);
      const res = await cancel(wid, run.id);
      assert.equal(res.statusCode, 409, status);
      assert.equal(res.json().error, "invalid_state");
    }
    assert.deepEqual(await events(run.id), []);
  });

  it("test 5: approving a run awaiting approval queues it with a resume job; a second approval is 409", async () => {
    const { wid, tid } = await createThread();
    const run = (await startRun(wid, tid)).json();
    await setStatus(run.id, "awaiting_approval");

    const res = await approve(wid, run.id, false);
    assert.equal(res.statusCode, 200);
    assert.equal(res.json().status, "queued");
    assert.equal(res.json().approval_decision, false);
    assert.deepEqual(await jobs("resume"), [{ payload: { run_id: run.id }, workspace_id: wid }]);

    const second = await approve(wid, run.id, true);
    assert.equal(second.statusCode, 409);
    assert.equal(second.json().error, "invalid_state");
    assert.equal((await jobs("resume")).length, 1);
    const { rows } = await client.query("SELECT approval_decision FROM runs WHERE id = $1", [run.id]);
    assert.equal(rows[0].approval_decision, false);
  });

  it("approval checks its body and the run's state", async () => {
    const { wid, tid } = await createThread();
    const run = (await startRun(wid, tid)).json();
    // A queued run is not waiting for approval.
    assert.equal((await approve(wid, run.id)).statusCode, 409);
    await setStatus(run.id, "awaiting_approval");
    for (const payload of [{}, { approve: "maybe" }, { approve: { yes: 1 } }]) {
      const res = await app.inject({
        method: "POST",
        url: `/workspaces/${wid}/runs/${run.id}/approval`,
        headers: headers(),
        payload,
      });
      assert.equal(res.statusCode, 400, JSON.stringify(payload));
    }
    assert.equal((await jobs("resume")).length, 0);
  });

  it("test 6: an approval racing a cancel never leaves both failed, and the run ends cancelled", async () => {
    const outcomes = new Map<string, number>();
    for (let i = 0; i < 20; i += 1) {
      const { wid, tid } = await createThread();
      const run = (await startRun(wid, tid)).json();
      await setStatus(run.id, "awaiting_approval");

      const [a, c] = await Promise.all([approve(wid, run.id), cancel(wid, run.id)]);
      const key = `approve ${a.statusCode}, cancel ${c.statusCode}`;
      outcomes.set(key, (outcomes.get(key) ?? 0) + 1);

      // Cancel always succeeds: either on the run awaiting approval, or on the run the approval queued.
      assert.equal(c.statusCode, 200, key);
      assert.equal(c.json().status, "cancelled");
      assert.ok([200, 409].includes(a.statusCode), key);
      if (a.statusCode === 409) assert.equal(a.json().error, "invalid_state");

      const { rows } = await client.query("SELECT status FROM runs WHERE id = $1", [run.id]);
      assert.equal(rows[0].status, "cancelled");
      assert.deepEqual(
        (await events(run.id)).map((e) => e.type),
        ["cancelled"],
      );
      const resumeJobs = (await jobs("resume")).filter((j) => j.payload.run_id === run.id);
      assert.equal(resumeJobs.length, a.statusCode === 200 ? 1 : 0, key);
    }
    // Shown with --test-reporter=spec; both orders are valid.
    console.log("approval/cancel race outcomes:", Object.fromEntries(outcomes));
  });
});
