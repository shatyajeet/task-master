import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { after, afterEach, before, beforeEach, describe, it } from "node:test";
import type { FastifyInstance } from "fastify";
import { MockAgent, getGlobalDispatcher, setGlobalDispatcher } from "undici";
import type { Dispatcher } from "undici";
import { buildApp } from "../src/app.ts";
import { loadConfig } from "../src/config.ts";
import { headers, makeUploadDir, resetDb, testDatabaseUrl } from "./helpers.ts";

const AGENT_URL = "http://127.0.0.1:8000";
const TOKEN = "s".repeat(64);
const TIMEOUT_MS = 300;
const MISSING_ID = "00000000-0000-7000-8000-000000000000";

const RESULTS = [
  {
    chunk_id: "019ac000-0000-7000-8000-000000000001",
    document_id: "019ac000-0000-7000-8000-000000000002",
    filename: "handbook.md",
    page: 1,
    text: "Every full-time employee earns 25 days of paid annual leave each calendar year.",
    score: 0.83,
  },
];

const GRAPH = {
  entities: [
    { id: "019ac000-0000-7000-8000-00000000000a", name: "Mira Patel", kind: "person" },
    { id: "019ac000-0000-7000-8000-00000000000b", name: "Tomas Berg", kind: "person" },
  ],
  relations: [
    {
      id: "019ac000-0000-7000-8000-00000000000c",
      source_id: "019ac000-0000-7000-8000-00000000000b",
      target_id: "019ac000-0000-7000-8000-00000000000a",
      type: "reports_to",
      document_id: "019ac000-0000-7000-8000-000000000002",
      filename: "project-kestrel.docx",
      chunk_id: "019ac000-0000-7000-8000-000000000003",
      page: 1,
      text: "Tomas Berg reports to Mira Patel.",
    },
  ],
};

interface SeenRequest {
  path: string;
  token: string | undefined;
  contentType: string | undefined;
  body: unknown;
}

/** Undici hands the reply callback its headers as an object or as a flat [name, value, ...] list. */
function headerValue(raw: unknown, name: string): string | undefined {
  const entries: [string, string][] = [];
  if (Array.isArray(raw)) {
    for (let i = 0; i + 1 < raw.length; i += 2) entries.push([String(raw[i]), String(raw[i + 1])]);
  } else if (raw && typeof raw === "object") {
    for (const [key, value] of Object.entries(raw)) entries.push([key, String(value)]);
  }
  return entries.find(([key]) => key.toLowerCase() === name)?.[1];
}

describe("search and graph", () => {
  let app: FastifyInstance;
  let uploadDir: string;
  let original: Dispatcher;
  let mock: MockAgent;
  let seen: SeenRequest[];

  before(async () => {
    uploadDir = await makeUploadDir();
    const config = loadConfig({
      ...process.env,
      DATABASE_URL: testDatabaseUrl(),
      UPLOAD_DIR: uploadDir,
      AGENT_URL,
      INTERNAL_TOKEN: TOKEN,
    });
    app = await buildApp({ ...config, logger: false, agentTimeoutMs: TIMEOUT_MS });
    original = getGlobalDispatcher();
  });

  after(async () => {
    setGlobalDispatcher(original);
    await app.close();
    await fs.rm(uploadDir, { recursive: true, force: true });
  });

  beforeEach(async () => {
    await resetDb();
    seen = [];
    mock = new MockAgent();
    mock.disableNetConnect();
    setGlobalDispatcher(mock);
  });

  afterEach(async () => {
    setGlobalDispatcher(original);
    await mock.close();
  });

  /** The agent answers `path` once with this status and body, and records the request. */
  function agentReplies(path: string, status: number, body: unknown) {
    return mock
      .get(AGENT_URL)
      .intercept({ path, method: "POST" })
      .reply((options) => {
        seen.push({
          path: options.path,
          token: headerValue(options.headers, "x-internal-token"),
          contentType: headerValue(options.headers, "content-type"),
          body: JSON.parse(String(options.body)),
        });
        return { statusCode: status, data: JSON.stringify(body), responseOptions: { headers: { "content-type": "application/json" } } };
      });
  }

  async function createWorkspace(): Promise<string> {
    const res = await app.inject({ method: "POST", url: "/workspaces", headers: headers(), payload: { name: "W" } });
    return res.json().id;
  }

  function get(url: string) {
    return app.inject({ method: "GET", url, headers: headers() });
  }

  it("passes the agent's search results through, sending the workspace, query and token", async () => {
    const wid = await createWorkspace();
    agentReplies("/search", 200, { results: RESULTS });

    const res = await get(`/workspaces/${wid}/search?q=${encodeURIComponent("How many days of annual leave?")}`);

    assert.equal(res.statusCode, 200);
    assert.deepEqual(res.json(), { results: RESULTS });
    assert.deepEqual(seen, [
      {
        path: "/search",
        token: TOKEN,
        contentType: "application/json",
        body: { workspace_id: wid, query: "How many days of annual leave?" },
      },
    ]);
  });

  it("passes the agent's graph through", async () => {
    const wid = await createWorkspace();
    agentReplies("/graph", 200, GRAPH);

    const res = await get(`/workspaces/${wid}/graph?entity=${encodeURIComponent("Tomas Berg")}`);

    assert.equal(res.statusCode, 200);
    assert.deepEqual(res.json(), GRAPH);
    assert.deepEqual(seen.map((r) => [r.path, r.token, r.body]), [
      ["/graph", TOKEN, { workspace_id: wid, entity: "Tomas Berg" }],
    ]);
  });

  it("turns an agent 500 into 502 agent_unavailable", async () => {
    const wid = await createWorkspace();
    agentReplies("/search", 500, { error: "internal", message: "boom" });
    agentReplies("/graph", 503, { error: "internal", message: "boom" });

    const search = await get(`/workspaces/${wid}/search?q=leave`);
    const graph = await get(`/workspaces/${wid}/graph?entity=Mira`);

    for (const res of [search, graph]) {
      assert.equal(res.statusCode, 502);
      assert.equal(res.json().error, "agent_unavailable");
      assert.equal(typeof res.json().message, "string");
      assert.doesNotMatch(res.json().message, /boom/);
    }
  });

  it("turns a network error into 502 agent_unavailable", async () => {
    const wid = await createWorkspace();
    // No interceptor, and real connections are off: the request fails as a network error would.

    const res = await get(`/workspaces/${wid}/search?q=leave`);

    assert.equal(res.statusCode, 502);
    assert.equal(res.json().error, "agent_unavailable");
  });

  it("turns a timeout into 502 agent_unavailable", async () => {
    const wid = await createWorkspace();
    agentReplies("/search", 200, { results: RESULTS }).delay(TIMEOUT_MS * 5);

    const started = Date.now();
    const res = await get(`/workspaces/${wid}/search?q=leave`);

    assert.equal(res.statusCode, 502);
    assert.equal(res.json().error, "agent_unavailable");
    assert.ok(Date.now() - started < TIMEOUT_MS * 4, "the request waited for the slow reply");
  });

  it("turns an agent 4xx (our own bad request) into 500 internal", async () => {
    const wid = await createWorkspace();
    agentReplies("/search", 422, { detail: "bad" });

    const res = await get(`/workspaces/${wid}/search?q=leave`);

    assert.equal(res.statusCode, 500);
    assert.deepEqual(res.json(), { error: "internal", message: "Internal server error" });
  });

  it("rejects a missing, empty or too-long query with 400, without calling the agent", async () => {
    const wid = await createWorkspace();

    const responses = await Promise.all([
      get(`/workspaces/${wid}/search`),
      get(`/workspaces/${wid}/search?q=`),
      get(`/workspaces/${wid}/search?q=${"x".repeat(1001)}`),
      get(`/workspaces/${wid}/graph`),
      get(`/workspaces/${wid}/graph?entity=`),
      get(`/workspaces/${wid}/graph?entity=${"x".repeat(201)}`),
    ]);

    assert.deepEqual(
      responses.map((r) => [r.statusCode, r.json().error]),
      Array(6).fill([400, "validation"]),
    );
    assert.deepEqual(seen, []);
  });

  it("accepts a query of exactly 1000 characters", async () => {
    const wid = await createWorkspace();
    agentReplies("/search", 200, { results: [] });

    const res = await get(`/workspaces/${wid}/search?q=${"x".repeat(1000)}`);

    assert.equal(res.statusCode, 200);
    assert.deepEqual(res.json(), { results: [] });
  });

  it("returns 404 for a missing or malformed workspace, without calling the agent", async () => {
    const responses = await Promise.all([
      get(`/workspaces/${MISSING_ID}/search?q=leave`),
      get(`/workspaces/not-a-uuid/search?q=leave`),
      get(`/workspaces/${MISSING_ID}/graph?entity=Mira`),
    ]);

    assert.deepEqual(
      responses.map((r) => [r.statusCode, r.json().error]),
      Array(3).fill([404, "not_found"]),
    );
    assert.deepEqual(seen, []);
  });
});
