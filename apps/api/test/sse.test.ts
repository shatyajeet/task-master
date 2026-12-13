import assert from "node:assert/strict";
import fs from "node:fs/promises";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { after, before, beforeEach, describe, it } from "node:test";
import type { FastifyInstance } from "fastify";
import pg from "pg";
import { formatEvent } from "../src/sse.ts";
import { headers, makeApp, makeUploadDir, resetDb, testDatabaseUrl } from "./helpers.ts";

interface Frame {
  id: number;
  event: string;
  data: unknown;
}

/** An open SSE response: frames arrive in `frames`, and `ended` settles when the server closes it. */
interface Stream {
  status: number;
  headers: http.IncomingHttpHeaders;
  frames: Frame[];
  raw: () => string;
  ended: Promise<void>;
  close: () => void;
}

function parseFrames(text: string): Frame[] {
  const frames: Frame[] = [];
  for (const block of text.split("\n\n")) {
    if (!block || block.startsWith(":")) continue;
    const fields = Object.fromEntries(
      block.split("\n").map((line) => {
        const at = line.indexOf(": ");
        return [line.slice(0, at), line.slice(at + 2)];
      }),
    );
    frames.push({ id: Number(fields.id), event: fields.event!, data: JSON.parse(fields.data!) });
  }
  return frames;
}

async function waitFor(check: () => boolean, what: string, timeoutMs = 5000): Promise<void> {
  const start = Date.now();
  while (!check()) {
    if (Date.now() - start > timeoutMs) throw new Error(`timed out waiting for ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
}

describe("run events over SSE", () => {
  let app: FastifyInstance;
  let uploadDir: string;
  let client: pg.Client;
  let port: number;

  before(async () => {
    uploadDir = await makeUploadDir();
    app = await makeApp(uploadDir);
    await app.listen({ host: "127.0.0.1", port: 0 });
    port = (app.server.address() as AddressInfo).port;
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

  /** A workspace, a thread and a run with the given status, inserted directly. */
  async function makeRun(status: string): Promise<{ wid: string; rid: string }> {
    const ws = await client.query("INSERT INTO workspaces (name) VALUES ('W') RETURNING id");
    const wid = ws.rows[0].id as string;
    const th = await client.query("INSERT INTO threads (workspace_id) VALUES ($1) RETURNING id", [wid]);
    const run = await client.query("INSERT INTO runs (workspace_id, thread_id, status) VALUES ($1, $2, $3) RETURNING id", [
      wid,
      th.rows[0].id,
      status,
    ]);
    return { wid, rid: run.rows[0].id as string };
  }

  /** Inserts one event and notifies, as the agent does. */
  async function addEvent(wid: string, rid: string, seq: number, type: string, data: object): Promise<void> {
    await client.query("BEGIN");
    await client.query("INSERT INTO run_events (workspace_id, run_id, seq, type, data) VALUES ($1, $2, $3, $4, $5)", [
      wid,
      rid,
      seq,
      type,
      JSON.stringify(data),
    ]);
    await client.query("SELECT pg_notify('run_events', $1)", [`${rid}:${seq}`]);
    await client.query("COMMIT");
  }

  function open(path: string, extra: Record<string, string> = {}): Promise<Stream> {
    return new Promise((resolve, reject) => {
      const req = http.get({ host: "127.0.0.1", port, path, headers: headers(extra) }, (res) => {
        let text = "";
        const stream: Stream = {
          status: res.statusCode ?? 0,
          headers: res.headers,
          frames: [],
          raw: () => text,
          ended: new Promise((done) => res.on("close", () => done())),
          close: () => req.destroy(),
        };
        res.setEncoding("utf8");
        res.on("data", (chunk: string) => {
          text += chunk;
          stream.frames = parseFrames(text);
        });
        resolve(stream);
      });
      req.on("error", reject);
    });
  }

  it("test 7: resumes after=1, then delivers the done event and closes", async () => {
    const { wid, rid } = await makeRun("running");
    await addEvent(wid, rid, 1, "text", { delta: "a" });
    await addEvent(wid, rid, 2, "text", { delta: "b" });
    await addEvent(wid, rid, 3, "tool_start", { tool_call_id: "call_0", name: "search_documents", args: { query: "q" } });

    const stream = await open(`/workspaces/${wid}/runs/${rid}/events?after=1`);
    assert.equal(stream.status, 200);
    assert.equal(stream.headers["content-type"], "text/event-stream");
    assert.equal(stream.headers["cache-control"], "no-store");
    assert.equal(stream.headers["connection"], "keep-alive");
    assert.equal(stream.headers["access-control-allow-origin"], "http://localhost:3000");
    assert.equal(stream.headers["x-content-type-options"], "nosniff");

    await waitFor(() => stream.frames.length === 2, "events 2 and 3");
    assert.deepEqual(stream.frames, [
      { id: 2, event: "text", data: { delta: "b" } },
      { id: 3, event: "tool_start", data: { tool_call_id: "call_0", name: "search_documents", args: { query: "q" } } },
    ]);

    await addEvent(wid, rid, 4, "done", { message_id: "m1" });
    await stream.ended;
    assert.deepEqual(stream.frames.map((f) => f.id), [2, 3, 4]);
    assert.deepEqual(stream.frames[2], { id: 4, event: "done", data: { message_id: "m1" } });
    // The wire format is exactly the contract's.
    assert.ok(stream.raw().endsWith('id: 4\nevent: done\ndata: {"message_id":"m1"}\n\n'));
    await waitFor(() => app.runStreams.size === 0 && app.runListener.subscribedRuns === 0, "unsubscribe");
  });

  it("test 8: a finished run with no events returns 204", async () => {
    const { wid, rid } = await makeRun("done");
    const res = await app.inject({ method: "GET", url: `/workspaces/${wid}/runs/${rid}/events`, headers: headers() });
    assert.equal(res.statusCode, 204);
    assert.equal(res.body, "");
  });

  it("replays a finished run's stored events and closes, even without an ending event after the resume point", async () => {
    const { wid, rid } = await makeRun("cancelled");
    await addEvent(wid, rid, 1, "text", { delta: "a" });
    await addEvent(wid, rid, 2, "cancelled", {});

    const all = await open(`/workspaces/${wid}/runs/${rid}/events`);
    await all.ended;
    assert.deepEqual(all.frames.map((f) => f.event), ["text", "cancelled"]);

    // A client that already saw the last event gets an empty stream that closes at once.
    const none = await open(`/workspaces/${wid}/runs/${rid}/events?after=2`);
    await none.ended;
    assert.equal(none.status, 200);
    assert.deepEqual(none.frames, []);
  });

  it("reads the resume point from Last-Event-ID when the query has none", async () => {
    const { wid, rid } = await makeRun("failed");
    for (let seq = 1; seq <= 3; seq += 1) await addEvent(wid, rid, seq, "text", { delta: String(seq) });
    await addEvent(wid, rid, 4, "error", { code: "job_failed", message: "x" });

    const byHeader = await open(`/workspaces/${wid}/runs/${rid}/events`, { "last-event-id": "2" });
    await byHeader.ended;
    assert.deepEqual(byHeader.frames.map((f) => f.id), [3, 4]);

    // The query wins over the header.
    const byQuery = await open(`/workspaces/${wid}/runs/${rid}/events?after=3`, { "last-event-id": "1" });
    await byQuery.ended;
    assert.deepEqual(byQuery.frames.map((f) => f.id), [4]);

    // A header that is not a number counts as 0.
    const bad = await open(`/workspaces/${wid}/runs/${rid}/events`, { "last-event-id": "abc" });
    await bad.ended;
    assert.deepEqual(bad.frames.map((f) => f.id), [1, 2, 3, 4]);
  });

  it("delivers the cancelled event written by the cancel route, and closes", async () => {
    const { wid, rid } = await makeRun("awaiting_approval");
    await addEvent(wid, rid, 1, "approval_required", { tool_calls: [] });

    const stream = await open(`/workspaces/${wid}/runs/${rid}/events`);
    await waitFor(() => stream.frames.length === 1, "approval_required");
    const res = await app.inject({ method: "POST", url: `/workspaces/${wid}/runs/${rid}/cancel`, headers: headers() });
    assert.equal(res.statusCode, 200);
    await stream.ended;
    assert.deepEqual(stream.frames.map((f) => f.event), ["approval_required", "cancelled"]);
  });

  it("unsubscribes when the client disconnects", async () => {
    const { wid, rid } = await makeRun("running");
    const stream = await open(`/workspaces/${wid}/runs/${rid}/events`);
    await waitFor(() => app.runListener.subscribedRuns === 1, "subscribe");
    stream.close();
    await waitFor(() => app.runStreams.size === 0 && app.runListener.subscribedRuns === 0, "unsubscribe");
  });

  it("catches up after the listener's connection is cut and comes back", async () => {
    const { wid, rid } = await makeRun("running");
    const stream = await open(`/workspaces/${wid}/runs/${rid}/events`);
    await waitFor(() => app.runListener.subscribedRuns === 1, "subscribe");

    const cut = await client.query(
      `SELECT pg_terminate_backend(pid) AS ok FROM pg_stat_activity
       WHERE datname = current_database() AND query = 'LISTEN run_events' AND pid <> pg_backend_pid()`,
    );
    assert.equal(cut.rows.length, 1);
    // Written while the listener is down: its notification is lost, so only the catch-up finds it.
    await addEvent(wid, rid, 1, "text", { delta: "while down" });
    await waitFor(() => stream.frames.length === 1, "catch-up after reconnect", 4000);
    assert.deepEqual(stream.frames[0], { id: 1, event: "text", data: { delta: "while down" } });

    // Notifications work again on the new connection.
    await addEvent(wid, rid, 2, "done", { message_id: "m" });
    await stream.ended;
    assert.deepEqual(stream.frames.map((f) => f.id), [1, 2]);
  });

  it("returns 404 for a missing run or one in another workspace, and 400 for a bad after", async () => {
    const a = await makeRun("running");
    const b = await makeRun("running");
    for (const url of [
      `/workspaces/${b.wid}/runs/${a.rid}/events`,
      `/workspaces/${a.wid}/runs/00000000-0000-7000-8000-000000000000/events`,
      `/workspaces/${a.wid}/runs/nope/events`,
    ]) {
      const res = await app.inject({ method: "GET", url, headers: headers() });
      assert.equal(res.statusCode, 404, url);
    }
    const bad = await app.inject({
      method: "GET",
      url: `/workspaces/${a.wid}/runs/${a.rid}/events?after=-1`,
      headers: headers(),
    });
    assert.equal(bad.statusCode, 400);
  });

  it("formats a frame as id, event and data lines", () => {
    assert.equal(formatEvent({ seq: 7, type: "text", data: { delta: "a\nb" } }), 'id: 7\nevent: text\ndata: {"delta":"a\\nb"}\n\n');
  });
});
