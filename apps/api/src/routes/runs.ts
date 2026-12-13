import type { FastifyInstance } from "fastify";
import type pg from "pg";
import { HttpError } from "../errors.ts";
import { enqueueJob } from "../jobs.ts";
import type { RunListener } from "../listener.ts";
import { streamRunEvents } from "../sse.ts";
import type { RunStreams } from "../sse.ts";
import { requireUuid } from "./workspaces.ts";

type RunStatus = "queued" | "running" | "awaiting_approval" | "done" | "failed" | "cancelled" | "expired";

interface RunRow {
  id: string;
  workspace_id: string;
  thread_id: string;
  status: RunStatus;
  cancel_requested_at: Date | null;
  approval_requested_at: Date | null;
  approval_decision: boolean | null;
  llm_calls: number;
  running_ms: number;
  error: string | null;
  created_at: Date;
  updated_at: Date;
  finished_at: Date | null;
}

const FINISHED: ReadonlySet<RunStatus> = new Set(["done", "failed", "cancelled", "expired"]);

/** `running_ms` is a bigint, which pg returns as a string. */
function toRun(row: RunRow): RunRow {
  return { ...row, running_ms: Number(row.running_ms) };
}

/** Postgres error code for a unique violation. */
const UNIQUE_VIOLATION = "23505";
const ONE_ACTIVE_RUN = "runs_one_active_per_thread";

function isActiveRunConflict(err: unknown): boolean {
  const e = err as { code?: string; constraint?: string };
  return e.code === UNIQUE_VIOLATION && e.constraint === ONE_ACTIVE_RUN;
}

/**
 * Appends a run event the way the agent does (`events.append`): an advisory lock on the run
 * serialises appends, the seq is the next one, and `pg_notify` announces `<run_id>:<seq>`.
 * Runs in the caller's transaction, so the row and the notification appear when it commits.
 */
async function appendRunEvent(
  client: pg.PoolClient,
  workspaceId: string,
  runId: string,
  type: string,
  data: Record<string, unknown>,
): Promise<number> {
  await client.query("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", [runId]);
  const { rows } = await client.query<{ seq: number }>(
    `INSERT INTO run_events (workspace_id, run_id, seq, type, data)
     VALUES ($1, $2, COALESCE((SELECT max(seq) FROM run_events WHERE run_id = $2), 0) + 1, $3, $4)
     RETURNING seq`,
    [workspaceId, runId, type, JSON.stringify(data)],
  );
  const seq = rows[0]!.seq;
  await client.query("SELECT pg_notify('run_events', $1)", [`${runId}:${seq}`]);
  return seq;
}

export function registerRunRoutes(app: FastifyInstance, listener: RunListener, streams: RunStreams): void {
  async function inTransaction<T>(fn: (client: pg.PoolClient) => Promise<T>): Promise<T> {
    const client = await app.db.connect();
    try {
      await client.query("BEGIN");
      const result = await fn(client);
      await client.query("COMMIT");
      return result;
    } catch (err) {
      await client.query("ROLLBACK").catch(() => undefined);
      throw err;
    } finally {
      client.release();
    }
  }

  async function requireThread(wid: string, tid: string): Promise<void> {
    const { rowCount } = await app.db.query("SELECT 1 FROM threads WHERE id = $1 AND workspace_id = $2", [tid, wid]);
    if (rowCount === 0) throw new HttpError(404, "not_found", "Thread not found");
  }

  async function findRun(wid: string, rid: string): Promise<RunRow> {
    const { rows } = await app.db.query<RunRow>(
      `SELECT id, workspace_id, thread_id, status, cancel_requested_at, approval_requested_at,
              approval_decision, llm_calls, running_ms, error, created_at, updated_at, finished_at
       FROM runs WHERE id = $1 AND workspace_id = $2`,
      [rid, wid],
    );
    if (rows.length === 0) throw new HttpError(404, "not_found", "Run not found");
    return toRun(rows[0]!);
  }

  async function activeRun(tid: string): Promise<RunRow | null> {
    const { rows } = await app.db.query<RunRow>(
      `SELECT id, workspace_id, thread_id, status, cancel_requested_at, approval_requested_at,
              approval_decision, llm_calls, running_ms, error, created_at, updated_at, finished_at
       FROM runs WHERE thread_id = $1 AND status IN ('queued','running','awaiting_approval')
       ORDER BY created_at DESC, id DESC LIMIT 1`,
      [tid],
    );
    return rows.length === 0 ? null : toRun(rows[0]!);
  }

  function runIds(params: { wid: string; rid: string }): { wid: string; rid: string } {
    return {
      wid: requireUuid(params.wid, "Workspace").toLowerCase(),
      rid: requireUuid(params.rid, "Run").toLowerCase(),
    };
  }

  app.get<{ Params: { wid: string; tid: string } }>("/workspaces/:wid/threads/:tid/runs/active", async (request) => {
    const wid = requireUuid(request.params.wid, "Workspace");
    const tid = requireUuid(request.params.tid, "Thread");
    await requireThread(wid, tid);
    return activeRun(tid);
  });

  app.post<{ Params: { wid: string; tid: string }; Body: { message: string } }>(
    "/workspaces/:wid/threads/:tid/runs",
    {
      schema: {
        body: {
          type: "object",
          properties: { message: { type: "string", minLength: 1, maxLength: 20000 } },
          required: ["message"],
          additionalProperties: false,
        },
      },
    },
    async (request, reply) => {
      const wid = requireUuid(request.params.wid, "Workspace");
      const tid = requireUuid(request.params.tid, "Thread");
      await requireThread(wid, tid);
      // A conflicting run can finish between the failed insert and the lookup; then try again.
      for (let attempt = 0; attempt < 3; attempt += 1) {
        try {
          const run = await inTransaction(async (client) => {
            const { rows } = await client.query<RunRow>(
              `INSERT INTO runs (workspace_id, thread_id) VALUES ($1, $2)
               RETURNING id, workspace_id, thread_id, status, cancel_requested_at, approval_requested_at,
                         approval_decision, llm_calls, running_ms, error, created_at, updated_at, finished_at`,
              [wid, tid],
            );
            const created = rows[0]!;
            await client.query(
              "INSERT INTO messages (workspace_id, thread_id, run_id, role, content) VALUES ($1, $2, $3, 'user', $4)",
              [wid, tid, created.id, request.body.message],
            );
            await enqueueJob(client, wid, "run", { run_id: created.id });
            return toRun(created);
          });
          return reply.status(201).send(run);
        } catch (err) {
          if (!isActiveRunConflict(err)) throw err;
          const active = await activeRun(tid);
          if (active) {
            throw new HttpError(409, "active_run", "The thread already has an active run", { run_id: active.id });
          }
        }
      }
      throw new HttpError(409, "active_run", "The thread already has an active run");
    },
  );

  app.get<{ Params: { wid: string; rid: string } }>("/workspaces/:wid/runs/:rid", async (request) => {
    const { wid, rid } = runIds(request.params);
    return findRun(wid, rid);
  });

  app.post<{ Params: { wid: string; rid: string } }>("/workspaces/:wid/runs/:rid/cancel", async (request) => {
    const { wid, rid } = runIds(request.params);
    const cancelled = await inTransaction(async (client) => {
      const { rows } = await client.query<RunRow>(
        `UPDATE runs SET status = 'cancelled', finished_at = now(), cancel_requested_at = now()
         WHERE id = $1 AND workspace_id = $2 AND status IN ('queued','awaiting_approval')
         RETURNING id, workspace_id, thread_id, status, cancel_requested_at, approval_requested_at,
                   approval_decision, llm_calls, running_ms, error, created_at, updated_at, finished_at`,
        [rid, wid],
      );
      if (rows.length === 0) return null;
      // G5: the only run event Fastify writes, in the same transaction as the status change.
      await appendRunEvent(client, wid, rid, "cancelled", {});
      return toRun(rows[0]!);
    });
    if (cancelled) return cancelled;

    // A running run stops when the agent next checks the flag; it stays `running` until then.
    const { rows } = await app.db.query<RunRow>(
      `UPDATE runs SET cancel_requested_at = now()
       WHERE id = $1 AND workspace_id = $2 AND status = 'running'
       RETURNING id, workspace_id, thread_id, status, cancel_requested_at, approval_requested_at,
                 approval_decision, llm_calls, running_ms, error, created_at, updated_at, finished_at`,
      [rid, wid],
    );
    if (rows.length > 0) return toRun(rows[0]!);

    const run = await findRun(wid, rid);
    throw new HttpError(409, "invalid_state", `A ${run.status} run cannot be cancelled`);
  });

  app.post<{ Params: { wid: string; rid: string }; Body: { approve: boolean } }>(
    "/workspaces/:wid/runs/:rid/approval",
    {
      schema: {
        body: {
          type: "object",
          properties: { approve: { type: "boolean" } },
          required: ["approve"],
          additionalProperties: false,
        },
      },
    },
    async (request) => {
      const { wid, rid } = runIds(request.params);
      const approved = await inTransaction(async (client) => {
        // G6: the run goes back to `queued`, and a `resume` job carries the decision to the agent.
        const { rows } = await client.query<RunRow>(
          `UPDATE runs SET status = 'queued', approval_decision = $3
           WHERE id = $1 AND workspace_id = $2 AND status = 'awaiting_approval'
           RETURNING id, workspace_id, thread_id, status, cancel_requested_at, approval_requested_at,
                     approval_decision, llm_calls, running_ms, error, created_at, updated_at, finished_at`,
          [rid, wid, request.body.approve],
        );
        if (rows.length === 0) return null;
        await enqueueJob(client, wid, "resume", { run_id: rid });
        return toRun(rows[0]!);
      });
      if (approved) return approved;
      const run = await findRun(wid, rid);
      throw new HttpError(409, "invalid_state", `A ${run.status} run is not waiting for approval`);
    },
  );

  app.get<{ Params: { wid: string; rid: string }; Querystring: { after?: number } }>(
    "/workspaces/:wid/runs/:rid/events",
    {
      schema: {
        querystring: {
          type: "object",
          properties: { after: { type: "integer", minimum: 0 } },
        },
      },
    },
    async (request, reply) => {
      const { wid, rid } = runIds(request.params);
      const run = await findRun(wid, rid);
      const finished = FINISHED.has(run.status);
      if (finished) {
        const { rowCount } = await app.db.query("SELECT 1 FROM run_events WHERE run_id = $1 LIMIT 1", [rid]);
        // G9: the events of a finished run were already deleted, so there is nothing to replay.
        if (rowCount === 0) return reply.status(204).send();
      }
      await streamRunEvents(app, listener, streams, reply, {
        runId: rid,
        after: request.query.after ?? lastEventId(request.headers["last-event-id"]),
        finished,
      });
      return reply;
    },
  );
}

/** The `Last-Event-ID` header as a seq, or 0 when it is missing or not a whole number. */
function lastEventId(header: string | string[] | undefined): number {
  const value = Array.isArray(header) ? header[0] : header;
  if (value === undefined || !/^\d{1,9}$/.test(value.trim())) return 0;
  return Number(value.trim());
}
