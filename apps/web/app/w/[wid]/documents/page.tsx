"use client";

import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import DocumentTable from "../../../../components/DocumentTable";
import UploadButton from "../../../../components/UploadButton";
import { ApiError, api } from "../../../../lib/api";
import type { TaskDocument } from "../../../../lib/api";

const REFRESH_MS = 2000;

function errorText(error: unknown): string {
  if (error instanceof ApiError) return `${error.error}: ${error.message}`;
  return "The API is not reachable.";
}

export default function DocumentsPage() {
  const { wid } = useParams<{ wid: string }>();
  const [documents, setDocuments] = useState<TaskDocument[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // Only the newest list request may update the table, so a slow poll cannot undo a delete.
  const latest = useRef(0);

  const load = useCallback(async () => {
    const id = ++latest.current;
    try {
      const list = await api.listDocuments(wid);
      if (id === latest.current) setDocuments(list);
    } catch (e) {
      if (id === latest.current) setError(errorText(e));
    }
  }, [wid]);

  useEffect(() => {
    void load();
  }, [load]);

  const working = (documents ?? []).some((d) => d.status === "queued" || d.status === "processing");
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => void load(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [working, load]);

  async function change(action: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(errorText(e));
    }
    await load();
    setBusy(false);
  }

  function remove(document: TaskDocument) {
    if (!window.confirm(`Delete document ${document.filename}?`)) return;
    void change(() => api.deleteDocument(wid, document.id));
  }

  return (
    <section>
      <p role="alert" className="alert">
        {error}
      </p>
      <div className="toolbar">
        <UploadButton busy={busy} onFile={(file) => void change(() => api.uploadDocument(wid, file))} />
      </div>
      {documents !== null && <DocumentTable documents={documents} busy={busy} onDelete={remove} />}
    </section>
  );
}
