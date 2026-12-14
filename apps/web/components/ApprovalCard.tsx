"use client";

export interface ApprovalCall {
  tool_call_id: string;
  name: string;
  args: Record<string, unknown>;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value ?? null);
}

/**
 * One tool call that waits for the user's answer. Every value is rendered as React text:
 * the model chose these arguments, so nothing here is a link or HTML.
 */
function CallCard({ call }: { call: ApprovalCall }) {
  return (
    <article className="approval-card" aria-label={`Approval for ${call.name}`}>
      <h3>{call.name}</h3>
      {call.name === "write_file" ? (
        <>
          <p>
            Path: <code className="approval-path">{text(call.args.path)}</code>
          </p>
          <pre className="approval-content">{text(call.args.content)}</pre>
        </>
      ) : call.name === "fetch_url" ? (
        <>
          <p>
            URL: <code className="approval-url">{text(call.args.url)}</code>
          </p>
          <p className="note">This URL did not come from a web search in this run.</p>
        </>
      ) : (
        <pre className="approval-content">{JSON.stringify(call.args, null, 2)}</pre>
      )}
    </article>
  );
}

/**
 * The calls a paused run asks about, one card each, and one Approve and one Reject button.
 * The approval route answers every call of the pause at once, so the buttons are shared.
 */
export default function ApprovalCard({
  calls,
  busy,
  onDecide,
}: {
  calls: ApprovalCall[];
  busy: boolean;
  onDecide: (approve: boolean) => void;
}) {
  return (
    <section className="approval" aria-label="Approval needed">
      <p>
        <strong>Approval needed.</strong>{" "}
        {calls.length === 1
          ? "The assistant wants to run this tool."
          : `The assistant wants to run these ${calls.length} tools. Your answer applies to all of them.`}
      </p>
      {calls.map((call) => (
        <CallCard key={call.tool_call_id} call={call} />
      ))}
      <div className="actions">
        <button type="button" disabled={busy} onClick={() => onDecide(true)}>
          Approve
        </button>
        <button type="button" disabled={busy} onClick={() => onDecide(false)}>
          Reject
        </button>
      </div>
    </section>
  );
}
