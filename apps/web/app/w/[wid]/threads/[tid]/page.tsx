"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import Chat from "../../../../../components/Chat";
import { api } from "../../../../../lib/api";

/** One thread: its title, a link back to the list, and the chat. */
export default function ThreadPage() {
  const { wid, tid } = useParams<{ wid: string; tid: string }>();
  const [title, setTitle] = useState("");
  const [missing, setMissing] = useState(false);

  // There is no route for one thread, so its title comes from the list.
  useEffect(() => {
    let current = true;
    api
      .listThreads(wid)
      .then((threads) => {
        if (!current) return;
        const thread = threads.find((t) => t.id === tid);
        if (thread) setTitle(thread.title);
        else setMissing(true);
      })
      .catch(() => {
        // The chat shows its own error when the API is not reachable.
      });
    return () => {
      current = false;
    };
  }, [wid, tid]);

  return (
    <section>
      <p>
        <Link href={`/w/${wid}/threads`}>All threads</Link>
      </p>
      {missing ? (
        <p role="alert" className="alert">
          This thread does not exist.
        </p>
      ) : (
        <>
          <h2>{title}</h2>
          <Chat wid={wid} tid={tid} />
        </>
      )}
    </section>
  );
}
