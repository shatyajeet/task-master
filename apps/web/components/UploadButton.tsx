"use client";

import type { ChangeEvent } from "react";

// The 14 extensions Fastify accepts (contracts.md). The API checks them again.
const EXTENSIONS = [
  "txt",
  "md",
  "pdf",
  "doc",
  "docx",
  "xls",
  "xlsx",
  "ppt",
  "pptx",
  "png",
  "jpg",
  "jpeg",
  "tif",
  "tiff",
];

const ACCEPT = EXTENSIONS.map((e) => `.${e}`).join(",");

interface Props {
  busy: boolean;
  onFile: (file: File) => void;
}

/** A button that opens the file picker and hands one chosen file to `onFile`. */
export default function UploadButton({ busy, onFile }: Props) {
  function choose(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    // Clear the input, so choosing the same file again still fires a change.
    event.target.value = "";
    if (file) onFile(file);
  }

  return (
    <label className={busy ? "button disabled" : "button"}>
      Upload document
      <input
        type="file"
        className="visually-hidden"
        accept={ACCEPT}
        disabled={busy}
        onChange={choose}
      />
    </label>
  );
}
