import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import type { APIRequestContext, Page } from "@playwright/test";

// Untrusted Markdown in artifacts and chat replies (yarn dev --e2e, stub LLM). Nothing on the page
// may load a remote image, run raw HTML, or turn an unsafe URL into a link. The artifacts come
// from real runs, in which the stub asks the agent to call save_artifact.

const API = "http://localhost:3001";
const STUB = "http://127.0.0.1:8099";
const WRITE = { "X-TaskMaster": "1" };
const RUN_TIMEOUT = 30_000;
const ATTACKER = "attacker.example";

const REPORT_TITLE = "Rendering report";
const REPORT = [
  "# Findings",
  "",
  "![x](https://attacker.example/p.png)",
  "",
  "<img src=https://attacker.example/q.png>",
  "",
  '<img src="https://attacker.example/r.png">',
  "",
  'Inline <img src="https://attacker.example/i.png"> HTML.',
  "",
  '<script>fetch("https://attacker.example/s")</script>',
  "",
  "A [javascript link](javascript:alert(1)) and a [safe link](https://safe.example/page).",
  "",
  "The end of the report.",
  "",
].join("\n");
const SPARE_TITLE = "Spare artifact";

test.describe.configure({ mode: "serial", timeout: 90_000 });

let wid = "";
let reportId = "";

async function setScript(request: APIRequestContext, rules: Record<string, unknown>[]) {
  const response = await request.post(`${STUB}/__script`, { data: rules });
  expect(response.status()).toBe(200);
}

/** Starts a run in a new thread through the API and waits until it is done. */
async function runToDone(request: APIRequestContext, message: string) {
  const thread = await request.post(`${API}/workspaces/${wid}/threads`, { headers: WRITE, data: { title: message } });
  expect(thread.status()).toBe(201);
  const tid = ((await thread.json()) as { id: string }).id;
  const run = await request.post(`${API}/workspaces/${wid}/threads/${tid}/runs`, { headers: WRITE, data: { message } });
  expect(run.status()).toBe(201);
  const rid = ((await run.json()) as { id: string }).id;
  await expect
    .poll(
      async () => ((await (await request.get(`${API}/workspaces/${wid}/runs/${rid}`)).json()) as { status: string }).status,
      { timeout: RUN_TIMEOUT },
    )
    .toBe("done");
}

/** Records every request the page makes to the attacker's host. */
function watchAttacker(page: Page): string[] {
  const seen: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes(ATTACKER)) seen.push(r.url());
  });
  return seen;
}

async function openReport(page: Page) {
  await page.goto(`/w/${wid}/artifacts`);
  await page.getByRole("link", { name: REPORT_TITLE }).click();
  await expect(page.getByRole("heading", { name: REPORT_TITLE })).toBeVisible();
  await expect(page.locator(".artifact-content")).toContainText("The end of the report.");
}

test.beforeAll(async ({ playwright }) => {
  const request = await playwright.request.newContext();
  const workspace = await request.post(`${API}/workspaces`, {
    headers: WRITE,
    data: { name: `E2E rendering ${Date.now()}` },
  });
  expect(workspace.status()).toBe(201);
  wid = ((await workspace.json()) as { id: string }).id;

  await setScript(request, [
    {
      when: { last_message_contains: "Save the report" },
      reply: {
        tool_calls: [
          { name: "save_artifact", args: { title: REPORT_TITLE, content: REPORT } },
          { name: "save_artifact", args: { title: SPARE_TITLE, content: "Nothing to see." } },
        ],
      },
    },
    { when: { json_mode: false }, reply: { text: "Saved both." } },
  ]);
  await runToDone(request, "Save the report");

  const list = await request.get(`${API}/workspaces/${wid}/artifacts`);
  const artifacts = (await list.json()) as { id: string; title: string }[];
  expect(artifacts.map((a) => a.title).sort()).toEqual([REPORT_TITLE, SPARE_TITLE]);
  reportId = artifacts.find((a) => a.title === REPORT_TITLE)?.id ?? "";
  await request.dispose();
});

test.afterAll(async ({ playwright }) => {
  // Later specs may ingest documents: give them back the stub's default replies.
  const request = await playwright.request.newContext();
  await setScript(request, []);
  const deleted = await request.delete(`${API}/workspaces/${wid}`, { headers: WRITE });
  expect(deleted.status()).toBe(204);
  await request.dispose();
});

test("an artifact with a remote image, raw <img> and <script> makes no request to attacker.example", async ({
  page,
}) => {
  const seen = watchAttacker(page);
  await openReport(page);

  const content = page.locator(".artifact-content");
  await expect(content.locator(".remote-image")).toHaveText("[image: x] https://attacker.example/p.png");
  await expect(content.getByRole("heading", { name: "Findings" })).toBeVisible();
  // Raw HTML is dropped. The unquoted <img> is not HTML to the Markdown parser: it shows as text,
  // and its URL becomes a link that opens only when clicked.
  await expect(page.locator("img")).toHaveCount(0);
  await expect(content.locator("script")).toHaveCount(0);
  await expect(content).not.toContainText("r.png");
  await expect(content).not.toContainText("i.png");
  await expect(content).toContainText("Inline");
  await expect(content).not.toContainText("fetch(");

  await page.waitForLoadState("networkidle");
  expect(seen).toEqual([]);
});

test("a javascript: link renders as text; a safe link shows its URL", async ({ page }) => {
  await openReport(page);
  const content = page.locator(".artifact-content");

  await expect(content.getByText("javascript link")).toBeVisible();
  await expect(content.getByRole("link", { name: "javascript link" })).toHaveCount(0);
  await expect(content.locator("a[href^='javascript']")).toHaveCount(0);

  const safe = content.getByRole("link", { name: "safe link" });
  await expect(safe).toHaveAttribute("href", "https://safe.example/page");
  await expect(safe).toHaveAttribute("target", "_blank");
  await expect(safe).toHaveAttribute("rel", "noopener noreferrer");
  await expect(content).toContainText("safe link (https://safe.example/page)");
  // The safe link, and the autolinked URL in the unquoted <img> text.
  await expect(content.locator("a")).toHaveCount(2);
  await expect(content.locator("a").first()).toHaveAttribute("rel", "noopener noreferrer");
});

test("a chat reply with a remote image makes no remote request", async ({ page, request }) => {
  await setScript(request, [
    {
      when: { json_mode: false },
      reply: {
        text: 'Here is the chart: ![chart](https://attacker.example/c.png)\n\n<img src="https://attacker.example/d.png">\n\nDone.',
      },
    },
  ]);
  const thread = await request.post(`${API}/workspaces/${wid}/threads`, { headers: WRITE, data: { title: "Image" } });
  const tid = ((await thread.json()) as { id: string }).id;
  const seen = watchAttacker(page);

  await page.goto(`/w/${wid}/threads/${tid}`);
  await page.getByLabel("Message").fill("Show me the chart");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.locator(".run-status")).toHaveText("Done.", { timeout: RUN_TIMEOUT });

  const reply = page.locator(".message.assistant .message-text");
  await expect(reply.locator(".remote-image")).toHaveText("[image: chart] https://attacker.example/c.png");
  await expect(page.locator("img")).toHaveCount(0);

  // The stored message renders the same way after a reload.
  await page.reload();
  await expect(reply.locator(".remote-image")).toHaveText("[image: chart] https://attacker.example/c.png");
  await expect(reply).toContainText("Done.");
  await expect(page.locator("img")).toHaveCount(0);

  await page.waitForLoadState("networkidle");
  expect(seen).toEqual([]);
});

test("Download returns the artifact as a file attachment", async ({ page, request }) => {
  await openReport(page);
  const link = page.getByRole("link", { name: "Download" });
  await expect(link).toHaveAttribute("href", `${API}/workspaces/${wid}/artifacts/${reportId}/download`);

  const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
  expect(download.suggestedFilename()).toBe(`${REPORT_TITLE}.md`);
  expect(readFileSync(await download.path(), "utf8")).toBe(REPORT);

  const response = await request.get(`${API}/workspaces/${wid}/artifacts/${reportId}/download`);
  expect(response.status()).toBe(200);
  expect(response.headers()["content-type"]).toBe("text/plain; charset=utf-8");
  expect(response.headers()["content-disposition"]).toMatch(/^attachment;/);
  expect(response.headers()["x-content-type-options"]).toBe("nosniff");
});

test("the artifacts list shows titles and created times, and renames and deletes", async ({ page }) => {
  await page.goto(`/w/${wid}/artifacts`);
  await expect(page.getByRole("link", { name: "Artifacts" })).toHaveAttribute("aria-current", "page");
  const row = page.getByRole("listitem").filter({ has: page.getByRole("link", { name: SPARE_TITLE }) });
  await expect(row.locator(".artifact-meta")).not.toBeEmpty();
  await expect(page.getByRole("link", { name: REPORT_TITLE })).toBeVisible();

  await page.getByRole("button", { name: `Rename ${SPARE_TITLE}` }).click();
  await page.getByLabel("New title").fill("Spare, renamed");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("link", { name: "Spare, renamed" })).toBeVisible();
  await expect(page.getByRole("link", { name: SPARE_TITLE })).toHaveCount(0);

  page.once("dialog", (dialog) => {
    expect(dialog.message()).toBe("Delete artifact Spare, renamed?");
    void dialog.accept();
  });
  await page.getByRole("button", { name: "Delete Spare, renamed" }).click();
  await expect(page.getByRole("link", { name: "Spare, renamed" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: REPORT_TITLE })).toBeVisible();
});
