import type { FastifyInstance, FastifyReply } from "fastify";
import { WEB_ORIGIN } from "./config.ts";
import type { RunListener } from "./listener.ts";

/** A `: ping` comment keeps the stream open through idle periods. */
export const SSE_PING_MS = 15_000;

/** After one of these, nothing more is written for the run, and the stream closes. */
export const ENDING_EVENTS: ReadonlySet<string> = new Set(["done", "cancelled", "expired", "error"]);

interface EventRow {
  seq: number;
  type: string;
  data: unknown;
}

export interface RunStreamOptions {
  runId: string;
  /** The resume point: rows with a larger `seq` are sent. */
  after: number;
  /** The run had already finished when the client connected, so no new rows will come. */
  finished: boolean;
}

/** One SSE frame, as contracts.md (Run events) gives it. */
export function formatEvent(row: EventRow): string {
  return `id: ${row.seq}\nevent: ${row.type}\ndata: ${JSON.stringify(row.data)}\n\n`;
}

/**
 * Every open stream, so the app can end them all when it closes. Otherwise `server.close()`
 * would wait for clients that never disconnect.
 */
export class RunStreams {
  private readonly open = new Set<() => void>();

  add(end: () => void): () => void {
    this.open.add(end);
    return () => this.open.delete(end);
  }

  get size(): number {
    return this.open.size;
  }

  endAll(): void {
    for (const end of [...this.open]) end();
  }
}

/**
 * Takes over the reply and streams the run's events: first every row after the resume point in
 * `seq` order, then new rows as the listener announces them. It closes after an event that ends
 * the run, when the client disconnects, or straight after the stored rows if the run had already
 * finished.
 */
export async function streamRunEvents(
  app: FastifyInstance,
  listener: RunListener,
  streams: RunStreams,
  reply: FastifyReply,
  options: RunStreamOptions,
): Promise<void> {
  const res = reply.raw;
  reply.hijack();
  // The reply is hijacked, so the CORS plugin's headers are not added: set them by hand.
  res.writeHead(200, {
    "Content-Type": "text/event-stream",
    "Cache-Control": "no-store",
    Connection: "keep-alive",
    "Access-Control-Allow-Origin": WEB_ORIGIN,
    "X-Content-Type-Options": "nosniff",
  });
  res.flushHeaders();

  let last = options.after;
  let closed = false;
  let busy = false;
  let again = false;

  const ping = setInterval(() => {
    if (!closed) res.write(": ping\n\n");
  }, SSE_PING_MS);

  const end = (): void => {
    if (closed) return;
    closed = true;
    clearInterval(ping);
    unsubscribe();
    forget();
    if (!res.writableEnded) res.end();
  };

  /** Sends every row after `last`. Calls that arrive while one is running make it read again. */
  const pump = async (): Promise<void> => {
    if (closed) return;
    if (busy) {
      again = true;
      return;
    }
    busy = true;
    try {
      do {
        again = false;
        const { rows } = await app.db.query<EventRow>(
          "SELECT seq, type, data FROM run_events WHERE run_id = $1 AND seq > $2 ORDER BY seq",
          [options.runId, last],
        );
        for (const row of rows) {
          if (closed) return;
          res.write(formatEvent(row));
          last = row.seq;
          if (ENDING_EVENTS.has(row.type)) {
            end();
            return;
          }
        }
      } while (again && !closed);
    } catch (err) {
      // The client resumes from the last id it saw.
      app.log.error({ err, runId: options.runId }, "reading run events failed");
      end();
    } finally {
      busy = false;
    }
  };

  // Subscribe before the first read, so a row committed in between is not missed.
  const unsubscribe = listener.subscribe(options.runId, () => void pump());
  const forget = streams.add(end);
  res.on("close", end);

  await pump();
  if (options.finished) end();
}
