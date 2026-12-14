import type { FastifyBaseLogger } from "fastify";
import pg from "pg";

/**
 * One pool for the whole process: at most 10 connections. It connects on first use.
 *
 * An idle connection that Postgres closes (a restart, or a test resetting the database) makes the
 * pool emit `error`. Without a listener Node would throw and stop the API. pg has already dropped
 * that connection, and opens a new one when it needs it, so logging is all there is to do.
 */
export function createPool(databaseUrl: string, log: FastifyBaseLogger): pg.Pool {
  const pool = new pg.Pool({ connectionString: databaseUrl, max: 10 });
  pool.on("error", (error) => {
    log.warn({ err: error }, "an idle database connection failed; it was removed from the pool");
  });
  return pool;
}
