import type { FastifyBaseLogger } from "fastify";
import pg from "pg";

/** Called when a run may have new events. It reads them from `run_events` itself. */
export type Subscriber = () => void;

/** Reconnect delays: 1, 2, 4, then 8 seconds for every later try. */
export const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000];

/**
 * One dedicated connection running `LISTEN run_events`, shared by every SSE stream.
 *
 * The agent and the cancel route send `pg_notify('run_events', '<run_id>:<seq>')`. On a
 * notification, every subscriber of that run is called. When the connection drops, it reconnects
 * with backoff, and then calls every subscriber, so streams catch up on anything they missed.
 */
export class RunListener {
  private readonly databaseUrl: string;
  private readonly log: FastifyBaseLogger;
  private readonly subscribers = new Map<string, Set<Subscriber>>();
  private client: pg.Client | null = null;
  private timer: NodeJS.Timeout | null = null;
  private failures = 0;
  private closed = false;
  private started = false;

  constructor(databaseUrl: string, log: FastifyBaseLogger) {
    this.databaseUrl = databaseUrl;
    this.log = log;
  }

  /** Starts connecting in the background. Failures are retried; they never throw. */
  start(): void {
    if (this.started || this.closed) return;
    this.started = true;
    void this.connect();
  }

  /** Adds a subscriber for one run. Returns the function that removes it. */
  subscribe(runId: string, fn: Subscriber): () => void {
    const key = runId.toLowerCase();
    let set = this.subscribers.get(key);
    if (!set) {
      set = new Set();
      this.subscribers.set(key, set);
    }
    set.add(fn);
    return () => {
      const current = this.subscribers.get(key);
      if (!current) return;
      current.delete(fn);
      if (current.size === 0) this.subscribers.delete(key);
    };
  }

  /** The number of runs with at least one subscriber (for tests). */
  get subscribedRuns(): number {
    return this.subscribers.size;
  }

  async close(): Promise<void> {
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    const client = this.client;
    this.client = null;
    if (client) await client.end().catch(() => undefined);
  }

  private async connect(): Promise<void> {
    if (this.closed) return;
    const client = new pg.Client({ connectionString: this.databaseUrl });
    let dropped = false;
    const drop = (err?: Error) => {
      if (dropped) return;
      dropped = true;
      if (this.client === client) this.client = null;
      client.end().catch(() => undefined);
      if (this.closed) return;
      this.log.warn({ err }, "run_events listener lost its connection");
      this.scheduleReconnect();
    };
    client.on("error", drop);
    client.on("end", () => drop());
    client.on("notification", (msg) => {
      if (msg.channel === "run_events" && msg.payload) this.notify(msg.payload);
    });
    try {
      await client.connect();
      await client.query("LISTEN run_events");
    } catch (err) {
      drop(err as Error);
      return;
    }
    if (this.closed || dropped) {
      await client.end().catch(() => undefined);
      return;
    }
    this.client = client;
    const reconnected = this.failures > 0;
    this.failures = 0;
    if (reconnected) this.log.info("run_events listener reconnected");
    // LISTEN is active only now: anything committed before it may have been missed.
    this.callAll();
  }

  private scheduleReconnect(): void {
    if (this.timer || this.closed) return;
    const delay = RECONNECT_DELAYS_MS[Math.min(this.failures, RECONNECT_DELAYS_MS.length - 1)]!;
    this.failures += 1;
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.connect();
    }, delay);
  }

  private notify(payload: string): void {
    const runId = payload.split(":", 1)[0]!.toLowerCase();
    for (const fn of this.subscribers.get(runId) ?? []) this.call(fn);
  }

  private callAll(): void {
    for (const set of this.subscribers.values()) for (const fn of set) this.call(fn);
  }

  private call(fn: Subscriber): void {
    try {
      fn();
    } catch (err) {
      this.log.error({ err }, "run_events subscriber failed");
    }
  }
}
