import type pg from "pg";

export type JobKind = "ingest" | "run" | "resume";

/**
 * Inserts a job and runs `NOTIFY jobs`, both on the caller's client. The caller owns the
 * transaction, so the job and the notification appear only when it commits.
 * Returns the job's ID.
 */
export async function enqueueJob(
  client: pg.PoolClient,
  workspaceId: string,
  kind: JobKind,
  payload: Record<string, string>,
): Promise<string> {
  const { rows } = await client.query<{ id: string }>(
    "INSERT INTO jobs (workspace_id, kind, payload) VALUES ($1, $2, $3) RETURNING id",
    [workspaceId, kind, JSON.stringify(payload)],
  );
  await client.query("NOTIFY jobs");
  return rows[0]!.id;
}
