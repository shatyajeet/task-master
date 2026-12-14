"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../lib/api";
import type { Workspace } from "../lib/api";

function errorText(error: unknown): string {
  if (error instanceof ApiError) return `${error.error}: ${error.message}`;
  return "The API is not reachable.";
}

/** The workspace list with create, rename and delete. Every error goes to one alert region. */
export default function WorkspaceList() {
  const [workspaces, setWorkspaces] = useState<Workspace[] | null>(null);
  const [error, setError] = useState("");
  const [newName, setNewName] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setWorkspaces(await api.listWorkspaces());
    } catch (e) {
      setError(errorText(e));
    }
  }, []);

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
    if (await change(() => api.createWorkspace(newName.trim()))) setNewName("");
  }

  async function rename(event: FormEvent, id: string) {
    event.preventDefault();
    if (await change(() => api.renameWorkspace(id, editName.trim()))) setEditingId(null);
  }

  async function remove(workspace: Workspace) {
    if (!window.confirm(`Delete workspace ${workspace.name} and all its documents?`)) return;
    await change(() => api.deleteWorkspace(workspace.id));
  }

  return (
    <>
      <p role="alert" className="alert">
        {error}
      </p>

      <form className="inline-form" onSubmit={create}>
        <label>
          Name
          <input
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            maxLength={200}
            required
          />
        </label>
        <button type="submit" disabled={busy || newName.trim() === ""}>
          Create
        </button>
      </form>

      {workspaces !== null && workspaces.length === 0 && <p>No workspaces yet.</p>}
      {workspaces !== null && workspaces.length > 0 && (
        <ul className="workspace-list">
          {workspaces.map((w) =>
            editingId === w.id ? (
              <li key={w.id}>
                <form className="inline-form" onSubmit={(e) => rename(e, w.id)}>
                  <label>
                    New name
                    <input
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      maxLength={200}
                      required
                      autoFocus
                    />
                  </label>
                  <button type="submit" disabled={busy || editName.trim() === ""}>
                    Save
                  </button>
                  <button type="button" onClick={() => setEditingId(null)}>
                    Cancel
                  </button>
                </form>
              </li>
            ) : (
              <li key={w.id}>
                <Link href={`/w/${w.id}/documents`}>{w.name}</Link>
                <span className="actions">
                  <button
                    type="button"
                    aria-label={`Rename ${w.name}`}
                    disabled={busy}
                    onClick={() => {
                      setEditingId(w.id);
                      setEditName(w.name);
                    }}
                  >
                    Rename
                  </button>
                  <button
                    type="button"
                    aria-label={`Delete ${w.name}`}
                    disabled={busy}
                    onClick={() => remove(w)}
                  >
                    Delete
                  </button>
                </span>
              </li>
            ),
          )}
        </ul>
      )}
    </>
  );
}
