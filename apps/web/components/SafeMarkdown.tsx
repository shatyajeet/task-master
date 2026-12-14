import Markdown from "react-markdown";
import type { Components } from "react-markdown";
import remarkGfm from "remark-gfm";

// Chat messages and artifacts are untrusted: they can hold text copied from documents and web pages.
// Raw HTML is dropped (skipHtml, and no plugin parses it back), remote images are never loaded, and only
// http, https and mailto links become links, each showing its full URL.

const LINK_PROTOCOLS = new Set(["http:", "https:", "mailto:"]);

function isAllowedLink(href: string | undefined): href is string {
  if (!href) return false;
  try {
    return LINK_PROTOCOLS.has(new URL(href).protocol);
  } catch {
    // A relative URL or one that does not parse: not a link.
    return false;
  }
}

const components: Components = {
  img({ src, alt }) {
    const url = typeof src === "string" ? src : "";
    return (
      <span className="remote-image">
        [image: {alt ?? ""}] {url}
      </span>
    );
  },
  a({ href, children }) {
    if (!isAllowedLink(href)) return <>{children}</>;
    return (
      <>
        <a href={href} target="_blank" rel="noopener noreferrer">
          {children}
        </a>{" "}
        ({href})
      </>
    );
  },
};

/** Untrusted Markdown, rendered without HTML, remote images or unsafe links. */
export default function SafeMarkdown({ text, className }: { text: string; className?: string }) {
  return (
    <div className={className ? `markdown ${className}` : "markdown"}>
      <Markdown remarkPlugins={[remarkGfm]} skipHtml components={components}>
        {text}
      </Markdown>
    </div>
  );
}
