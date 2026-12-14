"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../../../../lib/api";
import type { ArtifactSummary } from "../../../../lib/api";

function errorText(error: unknown): string {
  if (error instanceof ApiError) return `${error.error}: ${error.message}`;
  return "The API is not reachable.";
}

/** The workspace's artifacts, newest first: title, created time, rename and delete. */
export default function ArtifactsPage() {
  const { wid } = useParams<{ wid: string }>();
  const [artifacts, setArtifacts] = useState<ArtifactSummary[] | null>(null);
  const [error, setError] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setArtifacts(await api.listArtifacts(wid));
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

  async function rename(event: FormEvent, id: string) {
    event.preventDefault();
    if (await change(() => api.renameArtifact(wid, id, editTitle.trim()))) setEditingId(null);
  }

  async function remove(artifact: ArtifactSummary) {
    if (!window.confirm(`Delete artifact ${artifact.title}?`)) return;
    await change(() => api.deleteArtifact(wid, artifact.id));
  }

  return (
    <section>
      <p role="alert" className="alert">
        {error}
      </p>

      {artifacts !== null && artifacts.length === 0 && <p>No artifacts yet. The agent saves them from the chat.</p>}
      {artifacts !== null && artifacts.length > 0 && (
        <ul className="workspace-list">
          {artifacts.map((a) =>
            editingId === a.id ? (
              <li key={a.id}>
                <form className="inline-form" onSubmit={(e) => rename(e, a.id)}>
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
              <li key={a.id}>
                <span>
                  <Link href={`/w/${wid}/artifacts/${a.id}`}>{a.title}</Link>{" "}
                  <span className="artifact-meta">{new Date(a.created_at).toLocaleString()}</span>
                </span>
                <span className="actions">
                  <button
                    type="button"
                    aria-label={`Rename ${a.title}`}
                    disabled={busy}
                    onClick={() => {
                      setEditingId(a.id);
                      setEditTitle(a.title);
                    }}
                  >
                    Rename
                  </button>
                  <button type="button" aria-label={`Delete ${a.title}`} disabled={busy} onClick={() => remove(a)}>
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
