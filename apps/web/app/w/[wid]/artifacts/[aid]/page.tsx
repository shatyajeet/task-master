"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import SafeMarkdown from "../../../../../components/SafeMarkdown";
import { ApiError, api, artifactDownloadUrl } from "../../../../../lib/api";
import type { Artifact } from "../../../../../lib/api";

/** One artifact: its title, its content as safe Markdown, and a Download link. */
export default function ArtifactPage() {
  const { wid, aid } = useParams<{ wid: string; aid: string }>();
  const [artifact, setArtifact] = useState<Artifact | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let current = true;
    api
      .getArtifact(wid, aid)
      .then((a) => {
        if (current) setArtifact(a);
      })
      .catch((e: unknown) => {
        if (!current) return;
        if (e instanceof ApiError && e.status === 404) setError("This artifact does not exist.");
        else if (e instanceof ApiError) setError(`${e.error}: ${e.message}`);
        else setError("The API is not reachable.");
      });
    return () => {
      current = false;
    };
  }, [wid, aid]);

  return (
    <section>
      <p>
        <Link href={`/w/${wid}/artifacts`}>All artifacts</Link>
      </p>
      <p role="alert" className="alert">
        {error}
      </p>
      {artifact !== null && (
        <article>
          <h2>{artifact.title}</h2>
          <p className="artifact-meta">
            Created {new Date(artifact.created_at).toLocaleString()} ·{" "}
            <a href={artifactDownloadUrl(wid, artifact.id)}>Download</a>
          </p>
          <SafeMarkdown className="artifact-content" text={artifact.content} />
        </article>
      )}
    </section>
  );
}
