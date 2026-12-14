import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { after, before, describe, it } from "node:test";
import type { FastifyInstance } from "fastify";
import pg from "pg";
import { headers, makeApp, makeUploadDir, testDatabaseUrl } from "./helpers.ts";

async function waitFor(check: () => boolean, what: string, ms = 3000): Promise<void> {
  const deadline = Date.now() + ms;
  while (!check()) {
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
}

describe("database pool", () => {
  let app: FastifyInstance;
  let uploadDir: string;

  before(async () => {
    uploadDir = await makeUploadDir();
    app = await makeApp(uploadDir);
  });

  after(async () => {
    await app.close();
    await fs.rm(uploadDir, { recursive: true, force: true });
  });

  it("keeps the API running when Postgres closes an idle pooled connection", async () => {
    const { rows } = await app.db.query<{ pid: number }>("SELECT pg_backend_pid() AS pid");
    const pid = rows[0].pid;
    assert.equal(app.db.idleCount, 1);

    const admin = new pg.Client({ connectionString: testDatabaseUrl() });
    await admin.connect();
    try {
      const cut = await admin.query<{ ok: boolean }>("SELECT pg_terminate_backend($1) AS ok", [pid]);
      assert.equal(cut.rows[0].ok, true);
    } finally {
      await admin.end();
    }
    // Without the pool's error listener, this is where Node would throw and stop the process.
    await waitFor(() => app.db.totalCount === 0, "the dead connection to leave the pool");

    const res = await app.inject({ method: "GET", url: "/workspaces", headers: headers() });
    assert.equal(res.statusCode, 200);
    const again = await app.db.query<{ pid: number }>("SELECT pg_backend_pid() AS pid");
    assert.notEqual(again.rows[0].pid, pid);
  });
});
