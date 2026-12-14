"use client";

import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { ApiError, api } from "../../../lib/api";

const TABS = [
  { label: "Documents", segment: "documents" },
  { label: "Chat", segment: "threads" },
  { label: "Artifacts", segment: "artifacts" },
];

/** The workspace's name and its tabs, around every page under /w/<id>. */
export default function WorkspaceLayout({ children }: { children: ReactNode }) {
  const { wid } = useParams<{ wid: string }>();
  const pathname = usePathname();
  const [name, setName] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let current = true;
    api
      .getWorkspace(wid)
      .then((w) => {
        if (current) setName(w.name);
      })
      .catch((e: unknown) => {
        if (!current) return;
        if (e instanceof ApiError && e.status === 404) setError("This workspace does not exist.");
        else setError("The API is not reachable.");
      });
    return () => {
      current = false;
    };
  }, [wid]);

  return (
    <main>
      <nav className="crumbs">
        <Link href="/">Workspaces</Link>
        <Link href="/evals">Evals</Link>
      </nav>
      {error ? (
        <p role="alert" className="alert">
          {error}
        </p>
      ) : (
        <>
          <h1>{name}</h1>
          <nav className="tabs" aria-label="Workspace">
            {TABS.map((tab) => {
              const href = `/w/${wid}/${tab.segment}`;
              const active = pathname === href || pathname.startsWith(`${href}/`);
              return (
                <Link key={tab.segment} href={href} aria-current={active ? "page" : undefined}>
                  {tab.label}
                </Link>
              );
            })}
          </nav>
          {children}
        </>
      )}
    </main>
  );
}
