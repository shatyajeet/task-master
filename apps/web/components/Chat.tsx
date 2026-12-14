"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../lib/api";
import type { Message, Run, RunStatus } from "../lib/api";
import ApprovalCard from "./ApprovalCard";
import type { ApprovalCall } from "./ApprovalCard";
import { RunStream } from "./RunStream";
import type { RunEvent } from "./RunStream";

const MAX_MESSAGE = 20000;
// After a stream ended without events while its run still looks active, wait this long to retry.
const REATTACH_MS = 2000;

/** One step of the run being followed: a tool call, from its tool_start and tool_end events. */
interface Step {
  kind: "step";
  toolCallId: string;
  name: string;
  ok: boolean | null; // null while the tool is running
  summary: string;
}

interface Text {
  kind: "text";
  text: string;
}

type LiveItem = Step | Text;

function errorText(error: unknown): string {
  if (error instanceof ApiError) return `${error.error}: ${error.message}`;
  return "The API is not reachable.";
}

function statusText(status: RunStatus, stopping: boolean): string {
  if (stopping) return "Stopping…";
  if (status === "awaiting_approval") return "Waiting for your approval.";
  // A queued run and a running one look the same: no event says when the agent picks a run up.
  return "Working…";
}

function outcomeText(event: RunEvent): string {
  if (event.type === "done") return "Done.";
  if (event.type === "cancelled") return "Cancelled.";
  if (event.type === "expired") return "Expired: the approval was not answered in time.";
  const message = typeof event.data.message === "string" ? event.data.message : "";
  const code = typeof event.data.code === "string" ? event.data.code : "error";
  return `Error: ${code}${message ? `: ${message}` : ""}`;
}

/** How a finished run ended, for a page that did not see its ending event. */
function runOutcomeText(run: Run): string {
  if (run.status === "done") return "Done.";
  if (run.status === "cancelled") return "Cancelled.";
  if (run.status === "expired") return "Expired: the approval was not answered in time.";
  if (run.status === "failed") return `Error: ${run.error ?? "error"}`;
  return "";
}

/** A message's text. S22 replaces this placeholder with the safe Markdown component. */
function MessageText({ text }: { text: string }) {
  return <div className="message-text">{text}</div>;
}

function StepRow({ name, ok, summary }: { name: string; ok: boolean | null; summary: string }) {
  const state = ok === null ? "running" : ok ? "ok" : "failed";
  return (
    <li className={`step step-${state}`}>
      <span className="step-name">{name}</span>{" "}
      <span className="step-summary">{ok === null ? "running…" : summary}</span>
    </li>
  );
}

/** Applies one run event to the live items: text deltas join the text before them. */
function applyEvent(items: LiveItem[], event: RunEvent): LiveItem[] {
  const data = event.data;
  if (event.type === "text") {
    const delta = typeof data.delta === "string" ? data.delta : "";
    const last = items.at(-1);
    if (last?.kind === "text") return [...items.slice(0, -1), { kind: "text", text: last.text + delta }];
    return [...items, { kind: "text", text: delta }];
  }
  const toolCallId = String(data.tool_call_id ?? "");
  const name = String(data.name ?? "");
  if (event.type === "tool_start") {
    return [...items, { kind: "step", toolCallId, name, ok: null, summary: "" }];
  }
  if (event.type === "tool_end") {
    const ended: Step = { kind: "step", toolCallId, name, ok: data.ok === true, summary: String(data.summary ?? "") };
    // Tool call IDs can repeat across messages (G4), so match the latest step still running.
    for (let i = items.length - 1; i >= 0; i--) {
      const item = items[i];
      if (item.kind === "step" && item.toolCallId === toolCallId && item.ok === null) {
        return [...items.slice(0, i), ended, ...items.slice(i + 1)];
      }
    }
    // A rejected call ends without having started.
    return [...items, ended];
  }
  return items;
}

/** The chat of one thread: its messages, the active run's stream, approvals, Stop and the composer. */
export default function Chat({ wid, tid }: { wid: string; tid: string }) {
  const [messages, setMessages] = useState<Message[] | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [live, setLive] = useState<LiveItem[]>([]);
  const [approval, setApproval] = useState<ApprovalCall[] | null>(null);
  const [outcome, setOutcome] = useState("");
  const [error, setError] = useState("");
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [deciding, setDeciding] = useState(false);
  const [stopping, setStopping] = useState(false);

  const stream = useRef<RunStream | null>(null);
  const alive = useRef(false);
  const reattach = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Only the newest message list request may update the list, so a slow one cannot undo a newer one.
  const listSeq = useRef(0);

  const loadMessages = useCallback(async (): Promise<Message[] | null> => {
    const id = ++listSeq.current;
    const list = await api.listMessages(wid, tid);
    return id === listSeq.current ? list : null;
  }, [wid, tid]);

  const detach = useCallback(() => {
    stream.current?.stop();
    stream.current = null;
    if (reattach.current !== null) clearTimeout(reattach.current);
    reattach.current = null;
  }, []);

  // Loads the thread's messages and its active run, and follows that run if this page is not already.
  // With no active run, the status line says how the latest run ended, unless `ended` says this
  // page saw that run's ending event (which has the error's message too).
  const load = useCallback(
    async (afterGone?: string, ended = false) => {
      try {
        const [list, active] = await Promise.all([loadMessages(), api.getActiveRun(wid, tid)]);
        if (!alive.current) return;
        if (list !== null) setMessages(list);
        setRun(active);
        if (active === null) {
          detach();
          setLive([]);
          setApproval(null);
          setStopping(false);
          const lastRunId = list?.findLast((m) => m.run_id !== null)?.run_id ?? null;
          if (!ended && lastRunId !== null) {
            const last = await api.getRun(wid, lastRunId);
            if (alive.current) setOutcome(runOutcomeText(last));
          }
        } else if (stream.current === null || afterGone !== undefined) {
          if (afterGone === active.id) {
            reattach.current = setTimeout(() => {
              reattach.current = null;
              if (alive.current) follow(active);
            }, REATTACH_MS);
          } else {
            follow(active);
          }
        }
      } catch (e) {
        if (alive.current) setError(errorText(e));
      }
    },
    // `follow` is left out: it is declared below, and uses only these values, refs and setters.
    [wid, tid, detach, loadMessages],
  );

  // Follows a run from its first event: the page shows its steps and text from the events alone.
  function follow(target: Run) {
    detach();
    setLive([]);
    setApproval(null);
    setOutcome("");
    const next = new RunStream(wid, target.id, 0, {
      onEvent: (event) => {
        if (!alive.current || stream.current !== next) return;
        setLive((items) => applyEvent(items, event));
        if (event.type === "approval_required") {
          const calls = Array.isArray(event.data.tool_calls) ? (event.data.tool_calls as ApprovalCall[]) : [];
          setApproval(calls);
          setRun((r) => (r && r.id === target.id ? { ...r, status: "awaiting_approval" } : r));
        } else {
          setApproval(null);
          if (event.type === "text" || event.type === "tool_start" || event.type === "tool_end") {
            setRun((r) => (r && r.id === target.id ? { ...r, status: "running" } : r));
          }
        }
        if (event.type === "done" || event.type === "cancelled" || event.type === "expired" || event.type === "error") {
          setOutcome(outcomeText(event));
        }
      },
      onEnd: () => {
        if (!alive.current || stream.current !== next) return;
        stream.current = null;
        void load(undefined, true);
      },
      onGone: () => {
        if (!alive.current || stream.current !== next) return;
        stream.current = null;
        void load(target.id);
      },
    });
    stream.current = next;
    next.start();
  }

  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
      detach();
    };
  }, [load, detach]);

  async function send(event: FormEvent) {
    event.preventDefault();
    const text = draft.trim();
    if (text === "") return;
    setSending(true);
    setError("");
    try {
      const started = await api.createRun(wid, tid, text);
      setDraft("");
      setRun(started);
      setStopping(false);
      follow(started);
      const list = await loadMessages();
      if (alive.current && list !== null) setMessages(list);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.error === "active_run") {
        setError("A run is already active in this thread.");
        await load();
      } else {
        setError(errorText(e));
      }
    }
    setSending(false);
  }

  async function decide(approve: boolean) {
    if (run === null) return;
    setDeciding(true);
    setError("");
    try {
      const answered = await api.decideApproval(wid, run.id, approve);
      setApproval(null);
      setRun(answered);
    } catch (e) {
      setError(errorText(e));
      await load();
    }
    setDeciding(false);
  }

  async function stop() {
    if (run === null) return;
    setStopping(true);
    setError("");
    try {
      await api.cancelRun(wid, run.id);
    } catch (e) {
      // 409 invalid_state: the run ended meanwhile; its ending event is on the way.
      if (!(e instanceof ApiError && e.status === 409)) {
        setStopping(false);
        setError(errorText(e));
      }
    }
  }

  const active = run !== null;
  // The active run's steps and reply come from its events, so its stored rows (except the
  // user's message) are left out until it ends.
  const shown = (messages ?? []).filter((m) => !(active && m.run_id === run.id && m.role !== "user"));

  return (
    <section className="chat">
      <p role="alert" className="alert">
        {error}
      </p>

      {messages !== null && shown.length === 0 && !active && <p>No messages yet.</p>}
      <ol className="messages">
        {shown.map((m) =>
          m.role === "tool" ? (
            <li key={m.id} className="message tool">
              <ul className="steps">
                <StepRow name={m.tool_name ?? "tool"} ok={true} summary={m.content.slice(0, 200)} />
              </ul>
            </li>
          ) : (
            <li key={m.id} className={`message ${m.role}`}>
              <span className="message-role">{m.role === "user" ? "You" : "Assistant"}</span>
              <MessageText text={m.content} />
            </li>
          ),
        )}
        {active &&
          live.map((item, index) =>
            item.kind === "text" ? (
              <li key={index} className="message assistant live">
                <span className="message-role">Assistant</span>
                <MessageText text={item.text} />
              </li>
            ) : (
              <li key={index} className="message tool live">
                <ul className="steps">
                  <StepRow name={item.name} ok={item.ok} summary={item.summary} />
                </ul>
              </li>
            ),
          )}
      </ol>

      {active && approval !== null && approval.length > 0 && (
        <ApprovalCard calls={approval} busy={deciding} onDecide={(approve) => void decide(approve)} />
      )}

      <div className="run-bar">
        <p role="status" className="run-status">
          {active ? statusText(run.status, stopping) : outcome}
        </p>
        {active && (
          <button type="button" onClick={() => void stop()} disabled={stopping}>
            Stop
          </button>
        )}
      </div>

      <form className="composer" onSubmit={send}>
        <label className="visually-hidden" htmlFor="composer-text">
          Message
        </label>
        <textarea
          id="composer-text"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          maxLength={MAX_MESSAGE}
          rows={3}
          disabled={active || sending || messages === null}
          placeholder={active ? "Wait for the current run to finish." : "Ask about your documents…"}
        />
        <button type="submit" disabled={active || sending || messages === null || draft.trim() === ""}>
          Send
        </button>
      </form>
    </section>
  );
}
