"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../../../../lib/api";
import type { Thread } from "../../../../lib/api";

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.error === "active_run") return "This thread has a run in progress. Stop it before deleting the thread.";
    return `${error.error}: ${error.message}`;
  }
  return "The API is not reachable.";
}

/** The workspace's threads, newest first, with create, rename and delete. */
export default function ThreadsPage() {
  const { wid } = useParams<{ wid: string }>();
  const [threads, setThreads] = useState<Thread[] | null>(null);
  const [error, setError] = useState("");
  const [newTitle, setNewTitle] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setThreads(await api.listThreads(wid));
    } catch (e) {
      setError(errorText(e));
    }
  }, [wid]);

  useEffect(() => {
    void load();
  }, [load]);

  // Runs one change, shows its error if it fails, and reloads the list either way.
  async function change(action: () => Promise<unknown>): Promise<boolean> {
    setBusy(true);
    setError("");
    let ok = true;
    try {
      await action();
    } catch (e) {
      setError(errorText(e));
      ok = false;
    }
    await load();
    setBusy(false);
    return ok;
  }

  async function create(event: FormEvent) {
    event.preventDefault();
    const title = newTitle.trim();
    // An empty title gets the default, "New thread".
    if (await change(() => api.createThread(wid, title === "" ? undefined : title))) setNewTitle("");
  }

  async function rename(event: FormEvent, id: string) {
    event.preventDefault();
    if (await change(() => api.renameThread(wid, id, editTitle.trim()))) setEditingId(null);
  }

  async function remove(thread: Thread) {
    if (!window.confirm(`Delete thread ${thread.title} and its messages?`)) return;
    await change(() => api.deleteThread(wid, thread.id));
  }

  return (
    <section>
      <p role="alert" className="alert">
        {error}
      </p>

      <form className="inline-form" onSubmit={create}>
        <label>
          Title
          <input value={newTitle} onChange={(e) => setNewTitle(e.target.value)} maxLength={200} />
        </label>
        <button type="submit" disabled={busy}>
          New thread
        </button>
      </form>

      {threads !== null && threads.length === 0 && <p>No threads yet.</p>}
      {threads !== null && threads.length > 0 && (
        <ul className="workspace-list">
          {threads.map((t) =>
            editingId === t.id ? (
              <li key={t.id}>
                <form className="inline-form" onSubmit={(e) => rename(e, t.id)}>
                  <label>
                    New title
                    <input
                      value={editTitle}
                      onChange={(e) => setEditTitle(e.target.value)}
                      maxLength={200}
                      required
                      autoFocus
                    />
                  </label>
                  <button type="submit" disabled={busy || editTitle.trim() === ""}>
                    Save
                  </button>
                  <button type="button" onClick={() => setEditingId(null)}>
                    Cancel
                  </button>
                </form>
              </li>
            ) : (
              <li key={t.id}>
                <Link href={`/w/${wid}/threads/${t.id}`}>{t.title}</Link>
                <span className="actions">
                  <button
                    type="button"
                    aria-label={`Rename ${t.title}`}
                    disabled={busy}
                    onClick={() => {
                      setEditingId(t.id);
                      setEditTitle(t.title);
                    }}
                  >
                    Rename
                  </button>
                  <button
                    type="button"
                    aria-label={`Delete ${t.title}`}
                    disabled={busy}
                    onClick={() => remove(t)}
                  >
                    Delete
                  </button>
                </span>
              </li>
            ),
          )}
        </ul>
      )}
    </section>
  );
}
