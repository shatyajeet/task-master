import { existsSync, readFileSync, rmSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";
import type { APIRequestContext, Page } from "@playwright/test";

// The chat against the stub LLM (yarn dev --e2e). Each test sets its own stub script.
//
// This spec does not reset the database: a reset while the agent runs empties the `langgraph`
// schema its checkpointer set up at start-up, and runs would fail. It works in its own workspace.

const ROOT = resolve(__dirname, "..", "..", "..");
const OUT = resolve(ROOT, ".cache", "e2e", "out");
const API = "http://localhost:3001";
const STUB = "http://127.0.0.1:8099";
const WRITE = { "X-TaskMaster": "1" };
const RUN_TIMEOUT = 30_000;

type Rule = Record<string, unknown>;

test.describe.configure({ mode: "serial", timeout: 90_000 });

let wid = "";

async function setScript(request: APIRequestContext, rules: Rule[]) {
  const response = await request.post(`${STUB}/__script`, { data: rules });
  expect(response.status()).toBe(200);
}

async function newThread(request: APIRequestContext, title: string): Promise<string> {
  const response = await request.post(`${API}/workspaces/${wid}/threads`, { headers: WRITE, data: { title } });
  expect(response.status()).toBe(201);
  return ((await response.json()) as { id: string }).id;
}

async function openThread(page: Page, tid: string) {
  await page.goto(`/w/${wid}/threads/${tid}`);
  await expect(page.getByLabel("Message")).toBeEnabled();
}

async function send(page: Page, text: string) {
  await page.getByLabel("Message").fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

const status = (page: Page) => page.locator(".run-status");
const replies = (page: Page) => page.locator(".message.assistant .message-text");

test.beforeAll(async ({ playwright }) => {
  const request = await playwright.request.newContext();
  const response = await request.post(`${API}/workspaces`, {
    headers: WRITE,
    data: { name: `E2E chat ${Date.now()}` },
  });
  expect(response.status()).toBe(201);
  wid = ((await response.json()) as { id: string }).id;
  await request.dispose();
});

test.afterAll(async ({ playwright }) => {
  // Later specs ingest documents: give them back the stub's default replies.
  const request = await playwright.request.newContext();
  await setScript(request, []);
  // The database is reset only before the services start, so remove this spec's workspace:
  // documents.spec.ts expects an empty workspace list when it ends.
  const deleted = await request.delete(`${API}/workspaces/${wid}`, { headers: WRITE });
  expect(deleted.status()).toBe(204);
  await request.dispose();
});

test("a message gets a streamed reply that ends done, and still shows after a reload", async ({
  page,
  request,
}) => {
  const reply = "Hello from the stub. This reply arrives in small pieces.";
  await setScript(request, [{ when: { json_mode: false }, reply: { text: reply }, chunk_delay_ms: 20 }]);
  const tid = await newThread(request, "Streaming");
  await openThread(page, tid);

  await send(page, "Say hello");
  await expect(page.locator(".message.user .message-text")).toHaveText(["Say hello"]);
  await expect(status(page)).toHaveText("Done.", { timeout: RUN_TIMEOUT });
  await expect(replies(page)).toHaveText([reply]);
  await expect(page.getByLabel("Message")).toBeEnabled();

  await page.reload();
  await expect(replies(page)).toHaveText([reply]);
  await expect(page.locator(".message.user .message-text")).toHaveText(["Say hello"]);
  // The page did not see this run end, so it asks the API how the latest run ended.
  await expect(status(page)).toHaveText("Done.");
});

function writeFileScript(path: string, content: string): Rule[] {
  return [
    {
      when: { last_message_contains: "Please write the note" },
      reply: { tool_calls: [{ name: "write_file", args: { path, content } }] },
    },
    { when: { json_mode: false }, reply: { text: "Finished with the note." } },
  ];
}

test("write_file shows the approval card; approving writes the file", async ({ page, request }) => {
  const name = `e2e-approve-${Date.now()}.txt`;
  const target = resolve(OUT, name);
  rmSync(target, { force: true });
  const content = "Written by the chat test.\n<b>not bold</b>";
  await setScript(request, writeFileScript(name, content));
  const tid = await newThread(request, "Approve");
  await openThread(page, tid);

  await send(page, "Please write the note");
  const card = page.getByRole("region", { name: "Approval needed" });
  await expect(card).toBeVisible({ timeout: RUN_TIMEOUT });
  await expect(card.getByRole("heading", { name: "write_file" })).toBeVisible();
  await expect(card.locator(".approval-path")).toHaveText(name);
  await expect(card.locator("pre")).toHaveText(content);
  await expect(card.locator("b")).toHaveCount(0); // the content is text, not HTML
  await expect(status(page)).toHaveText("Waiting for your approval.");
  expect(existsSync(target)).toBe(false);

  await card.getByRole("button", { name: "Approve" }).click();
  await expect(status(page)).toHaveText("Done.", { timeout: RUN_TIMEOUT });
  await expect(card).toHaveCount(0);
  await expect(replies(page)).toHaveText(["Finished with the note."]);
  expect(readFileSync(target, "utf8")).toBe(content);
  rmSync(target, { force: true });
});

test("rejecting write_file creates no file", async ({ page, request }) => {
  const name = `e2e-reject-${Date.now()}.txt`;
  const target = resolve(OUT, name);
  rmSync(target, { force: true });
  await setScript(request, writeFileScript(name, "Should never be written."));
  const tid = await newThread(request, "Reject");
  await openThread(page, tid);

  await send(page, "Please write the note");
  const card = page.getByRole("region", { name: "Approval needed" });
  await expect(card).toBeVisible({ timeout: RUN_TIMEOUT });
  await card.getByRole("button", { name: "Reject" }).click();

  await expect(page.locator(".step").filter({ hasText: "write_file: rejected" })).toBeVisible({
    timeout: RUN_TIMEOUT,
  });
  await expect(status(page)).toHaveText("Done.", { timeout: RUN_TIMEOUT });
  expect(existsSync(target)).toBe(false);
});

test("while awaiting approval, another message is blocked and the API answers 409", async ({
  page,
  context,
  request,
}) => {
  const name = `e2e-blocked-${Date.now()}.txt`;
  await setScript(request, writeFileScript(name, "Blocked test."));
  const tid = await newThread(request, "Blocked");
  // A second tab opened before the run starts still has an enabled composer.
  const other = await context.newPage();
  await openThread(other, tid);
  await openThread(page, tid);

  await send(page, "Please write the note");
  await expect(page.getByRole("region", { name: "Approval needed" })).toBeVisible({ timeout: RUN_TIMEOUT });
  await expect(page.getByLabel("Message")).toBeDisabled();
  await expect(page.getByRole("button", { name: "Send" })).toBeDisabled();

  const response = await request.post(`${API}/workspaces/${wid}/threads/${tid}/runs`, {
    headers: WRITE,
    data: { message: "Another message" },
  });
  expect(response.status()).toBe(409);
  expect(((await response.json()) as { error: string }).error).toBe("active_run");

  await send(other, "Another message from the second tab");
  await expect(other.getByRole("alert").filter({ hasText: "A run is already active in this thread." })).toBeVisible();
  // The second tab then follows the active run.
  await expect(other.getByRole("region", { name: "Approval needed" })).toBeVisible();
  await expect(other.getByLabel("Message")).toBeDisabled();

  // Clean up: Stop cancels the run that waits for approval, in both tabs.
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(status(page)).toHaveText("Cancelled.", { timeout: RUN_TIMEOUT });
  await expect(status(other)).toHaveText("Cancelled.", { timeout: RUN_TIMEOUT });
  expect(existsSync(resolve(OUT, name))).toBe(false);
  await other.close();
});

test("Stop during a slow stub reply ends the run as cancelled", async ({ page, request }) => {
  // The slow reply is a tool call: the agent checks the cancel flag before it runs the tool.
  await setScript(request, [
    {
      when: { last_message_contains: "slow question" },
      reply: { tool_calls: [{ name: "search_documents", args: { query: "anything" } }] },
      delay_ms: 5000,
    },
    { when: { json_mode: false }, reply: { text: "This reply should never come." } },
  ]);
  await request.post(`${STUB}/__reset`);
  const tid = await newThread(request, "Stop");
  await openThread(page, tid);

  await send(page, "A slow question");
  // Wait until the agent is waiting on the stub's reply.
  await expect
    .poll(async () => ((await (await request.get(`${STUB}/__requests`)).json()) as { count: number }).count, {
      timeout: RUN_TIMEOUT,
    })
    .toBeGreaterThanOrEqual(1);
  await expect(status(page)).toHaveText("Working…");

  await page.getByRole("button", { name: "Stop" }).click();
  await expect(status(page)).toHaveText("Stopping…");
  await expect(status(page)).toHaveText("Cancelled.", { timeout: RUN_TIMEOUT });
  await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);
  await expect(replies(page)).toHaveCount(0);
  await expect(page.getByLabel("Message")).toBeEnabled();
});

test("reloading during a stream resumes without duplicating text", async ({ page, request }) => {
  const reply = Array.from({ length: 30 }, (_, i) => `Part ${i + 1}.`).join(" ");
  // About 70 chunks of 4 characters, 80 ms apart: some 5.5 seconds of streaming.
  await setScript(request, [{ when: { json_mode: false }, reply: { text: reply }, chunk_delay_ms: 80 }]);
  const tid = await newThread(request, "Reload");
  await openThread(page, tid);

  await send(page, "Count slowly");
  const live = page.locator(".message.assistant.live .message-text");
  await expect(live).toContainText("Part 3.", { timeout: RUN_TIMEOUT });
  const before = (await live.textContent()) ?? "";
  expect(before.length).toBeLessThan(reply.length);

  await page.reload();
  // After the reload the page replays the run's events from the start, then follows it live.
  await expect(live).toContainText("Part 1.", { timeout: RUN_TIMEOUT });
  // Until the run ends, the text on screen is always the start of the reply, never a repeat.
  let samples = 0;
  const deadline = Date.now() + RUN_TIMEOUT;
  while ((await status(page).textContent()) !== "Done.") {
    expect(Date.now(), `still "${await status(page).textContent()}" after ${RUN_TIMEOUT} ms`).toBeLessThan(deadline);
    const text = (await live.textContent({ timeout: 1000 }).catch(() => null)) ?? "";
    if (text !== "") {
      expect(reply.startsWith(text), `streamed text "${text}" is not a prefix of the reply`).toBe(true);
      samples += 1;
    }
    await page.waitForTimeout(100);
  }
  expect(samples).toBeGreaterThan(3);
  await expect(replies(page)).toHaveText([reply]);
});

test("create, rename and delete a thread", async ({ page }) => {
  await page.goto(`/w/${wid}/threads`);
  await expect(page.getByRole("link", { name: "Chat" })).toHaveAttribute("aria-current", "page");
  await page.getByLabel("Title", { exact: true }).fill("Planning notes");
  await page.getByRole("button", { name: "New thread" }).click();
  const link = page.getByRole("link", { name: "Planning notes" });
  await expect(link).toBeVisible();

  await page.getByRole("button", { name: "Rename Planning notes" }).click();
  await page.getByLabel("New title").fill("Planning, renamed");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("link", { name: "Planning, renamed" })).toBeVisible();

  await page.getByRole("link", { name: "Planning, renamed" }).click();
  await expect(page).toHaveURL(/\/threads\/[0-9a-f-]+$/);
  await expect(page.getByRole("heading", { name: "Planning, renamed" })).toBeVisible();
  await expect(page.getByText("No messages yet.")).toBeVisible();
  await page.getByRole("link", { name: "All threads" }).click();

  page.once("dialog", (dialog) => {
    expect(dialog.message()).toBe("Delete thread Planning, renamed and its messages?");
    void dialog.accept();
  });
  await page.getByRole("button", { name: "Delete Planning, renamed" }).click();
  await expect(page.getByRole("link", { name: "Planning, renamed" })).toHaveCount(0);
});
