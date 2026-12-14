import { runEventsUrl } from "../lib/api";

/** Every event type a run's stream carries (contracts.md § Run events). */
export const EVENT_TYPES = [
  "text",
  "tool_start",
  "tool_end",
  "approval_required",
  "done",
  "cancelled",
  "expired",
  "error",
] as const;

export type RunEventType = (typeof EVENT_TYPES)[number];

/** The event types that end a run, after which the server closes the stream. */
export const ENDING_TYPES: ReadonlySet<RunEventType> = new Set(["done", "cancelled", "expired", "error"]);

export interface RunEvent {
  seq: number;
  type: RunEventType;
  data: Record<string, unknown>;
}

export interface RunStreamHandlers {
  /** Called once per event, in order, never twice for the same `seq`. */
  onEvent: (event: RunEvent) => void;
  /** Called after an event that ends the run. The stream is closed by then. */
  onEnd: (event: RunEvent) => void;
  /** Called when the stream closed before any event: a 204, so the run's events are gone. */
  onGone: () => void;
}

const BACKOFF_MS = [1000, 2000, 4000, 8000];

/**
 * Follows one run's events over EventSource, resuming with `?after=<lastSeq>` (G9).
 *
 * On an error it closes the connection and opens a new one after 1, 2, 4 or 8 seconds (capped).
 * A connection that is closed for good before any event arrives means a 204: `onGone` is called.
 */
export class RunStream {
  private source: EventSource | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private failures = 0;
  private stopped = false;
  private readonly workspaceId: string;
  private readonly runId: string;
  private lastSeq: number;
  private readonly handlers: RunStreamHandlers;

  /** Follows the run's events after `lastSeq` (0 for all of them). */
  constructor(workspaceId: string, runId: string, lastSeq: number, handlers: RunStreamHandlers) {
    this.workspaceId = workspaceId;
    this.runId = runId;
    this.lastSeq = lastSeq;
    this.handlers = handlers;
  }

  get seq(): number {
    return this.lastSeq;
  }

  start(): void {
    this.open();
  }

  /** Closes the stream for good. No handler is called after this. */
  stop(): void {
    this.stopped = true;
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
    this.source?.close();
    this.source = null;
  }

  private open(): void {
    if (this.stopped) return;
    const source = new EventSource(runEventsUrl(this.workspaceId, this.runId, this.lastSeq));
    this.source = source;
    let received = false;

    for (const type of EVENT_TYPES) {
      source.addEventListener(type, (message: MessageEvent<string>) => {
        if (this.stopped || this.source !== source) return;
        const seq = Number(message.lastEventId);
        // A replayed event this page has already handled is skipped.
        if (!Number.isInteger(seq) || seq <= this.lastSeq) return;
        received = true;
        this.failures = 0;
        this.lastSeq = seq;
        let data: Record<string, unknown> = {};
        try {
          data = JSON.parse(message.data) as Record<string, unknown>;
        } catch {
          // Fastify always sends JSON; an unreadable body is treated as empty.
        }
        const event: RunEvent = { seq, type, data };
        this.handlers.onEvent(event);
        if (ENDING_TYPES.has(type)) {
          this.stop();
          this.handlers.onEnd(event);
        }
      });
    }

    source.addEventListener("error", () => {
      if (this.stopped || this.source !== source) return;
      // CLOSED without any event: the server answered with something other than a stream (204).
      const gone = source.readyState === EventSource.CLOSED && !received;
      source.close();
      this.source = null;
      if (gone) {
        this.stopped = true;
        this.handlers.onGone();
        return;
      }
      const delay = BACKOFF_MS[Math.min(this.failures, BACKOFF_MS.length - 1)];
      this.failures += 1;
      this.timer = setTimeout(() => {
        this.timer = null;
        this.open();
      }, delay);
    });
  }
}
