"use client";

import type { TaskDocument } from "../lib/api";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

interface Props {
  documents: TaskDocument[];
  busy: boolean;
  onDelete: (document: TaskDocument) => void;
}

/** The workspace's documents: filename, status, pages, size and created time. */
export default function DocumentTable({ documents, busy, onDelete }: Props) {
  if (documents.length === 0) return <p>No documents yet.</p>;

  return (
    <table className="documents">
      <thead>
        <tr>
          <th scope="col">Filename</th>
          <th scope="col">Status</th>
          <th scope="col">Pages</th>
          <th scope="col">Size</th>
          <th scope="col">Created</th>
          <th scope="col">
            <span className="visually-hidden">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {documents.map((d) => (
          <tr key={d.id}>
            <td>{d.filename}</td>
            <td>
              <span className={`status status-${d.status}`}>{d.status}</span>
              {d.error && <div className="status-error">{d.error}</div>}
            </td>
            <td className="number">{d.page_count ?? "–"}</td>
            <td className="number">{formatSize(d.size_bytes)}</td>
            <td>{new Date(d.created_at).toLocaleString()}</td>
            <td>
              <button
                type="button"
                aria-label={`Delete ${d.filename}`}
                disabled={busy}
                onClick={() => onDelete(d)}
              >
                Delete
              </button>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
