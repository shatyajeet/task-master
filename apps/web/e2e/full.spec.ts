import { existsSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";
import type { APIRequestContext, Page } from "@playwright/test";

// The whole product, end to end, against yarn dev --e2e: real OCR and LibreOffice, the real agent,
// and the stub LLM in place of the model. One test walks the scenario in order.
//
// Like the other specs, it does not reset the database (playwright.config.ts does that before the
// services start). It works in its own workspace and deletes it at the end.

const ROOT = resolve(__dirname, "..", "..", "..");
const DOCUMENTS = resolve(ROOT, "evals", "documents");
const UPLOADS = resolve(ROOT, ".cache", "e2e", "uploads");
const OUT = resolve(ROOT, ".cache", "e2e", "out");
const API = "http://localhost:3001";
const STUB = "http://127.0.0.1:8099";
const WRITE = { "X-TaskMaster": "1" };
const RUN_TIMEOUT = 30_000;
const INGEST_TIMEOUT = 240_000;

const WORKSPACE = `E2E full ${Date.now()}`;
const FILES = ["handbook.md", "contract.pdf", "budget.xlsx"];

const QUESTION = "How many days of annual leave do employees get?";
const ANSWER = "Every full-time employee earns 25 days of paid annual leave each year (handbook.md, page 1).";
const NOTE_PATH = `e2e-full-${Date.now()}.md`;
const NOTE = "# Leave\n\nEmployees earn 25 days of paid annual leave.\n";
const REPORT_TITLE = "Leave summary";
const REPORT = "# Leave summary\n\n- 25 days of paid annual leave\n- Up to 5 days carried over\n";

// contract.pdf states that Mira Patel leads Project Kestrel; the handbook and budget do not.
const CONTRACT_TEXT = "Mira Patel leads Project Kestrel";
const EXTRACTION = {
  entities: [
    { name: "Mira Patel", kind: "person" },
    { name: "Project Kestrel", kind: "project" },
  ],
  // "$chunk_id" becomes the ID of the first chunk the stub is shown (see stub_llm.py).
  relations: [{ source: "Mira Patel", target: "Project Kestrel", type: "leads", chunk_id: "$chunk_id" }],
};

type Rule = Record<string, unknown>;
interface DocumentRow {
  id: string;
  filename: string;
  status: string;
}
interface SearchResults {
  results: { document_id: string; filename: string }[];
}
interface Graph {
  entities: { name: string }[];
  relations: { document_id: string; filename: string; type: string }[];
}

test.describe.configure({ timeout: 600_000 });

let wid = "";

async function setScript(request: APIRequestContext, rules: Rule[]) {
  const response = await request.post(`${STUB}/__script`, { data: rules });
  expect(response.status()).toBe(200);
}

async function search(request: APIRequestContext, query: string): Promise<SearchResults> {
  const response = await request.get(`${API}/workspaces/${wid}/search`, { params: { q: query } });
  expect(response.status()).toBe(200);
  return (await response.json()) as SearchResults;
}

async function graph(request: APIRequestContext, entity: string): Promise<Graph> {
  const response = await request.get(`${API}/workspaces/${wid}/graph`, { params: { entity } });
  expect(response.status()).toBe(200);
  return (await response.json()) as Graph;
}

async function send(page: Page, text: string) {
  await expect(page.getByLabel("Message")).toBeEnabled({ timeout: RUN_TIMEOUT });
  await page.getByLabel("Message").fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

test.afterAll(async ({ playwright }) => {
  // Give later specs the stub's default replies, and remove the workspace if a step failed
  // before step 7 deleted it.
  const request = await playwright.request.newContext();
  await setScript(request, []);
  if (wid !== "") await request.delete(`${API}/workspaces/${wid}`, { headers: WRITE });
  rmSync(resolve(OUT, NOTE_PATH), { force: true });
  await request.dispose();
});

test("the whole scenario: upload, ask, approve a file, save an artifact, delete", async ({ page, request }) => {
  const status = page.locator(".run-status");
  const replies = page.locator(".message.assistant .message-text");
  let contractId = "";

  await test.step("1. create a workspace", async () => {
    await page.goto("/");
    await page.getByLabel("Name", { exact: true }).fill(WORKSPACE);
    await page.getByRole("button", { name: "Create" }).click();
    await page.getByRole("link", { name: WORKSPACE }).click();
    await expect(page).toHaveURL(/\/w\/[0-9a-f-]+\/documents$/);
    wid = /\/w\/([0-9a-f-]+)\/documents$/.exec(page.url())?.[1] ?? "";
    expect(wid).not.toBe("");
    await expect(page.getByRole("heading", { name: WORKSPACE })).toBeVisible();
  });

  await test.step("2. upload handbook.md, contract.pdf and budget.xlsx, and wait until all are ready", async () => {
    // Extraction asks the stub for JSON: contract.pdf's chunks get one relation, the others none.
    await setScript(request, [
      { when: { json_mode: true, last_message_contains: CONTRACT_TEXT }, reply: { json: EXTRACTION } },
    ]);
    for (const file of FILES) {
      await page.locator('input[type="file"]').setInputFiles(resolve(DOCUMENTS, file));
      await expect(page.getByRole("row", { name: new RegExp(file.replace(".", "\\.")) })).toBeVisible();
    }
    for (const file of FILES) {
      const row = page.getByRole("row", { name: new RegExp(file.replace(".", "\\.")) });
      await expect(row.getByText("ready", { exact: true })).toBeVisible({ timeout: INGEST_TIMEOUT });
    }
    const list = await request.get(`${API}/workspaces/${wid}/documents`);
    const documents = (await list.json()) as DocumentRow[];
    expect(documents.map((d) => [d.filename, d.status]).sort()).toEqual(FILES.map((f) => [f, "ready"]).sort());
    contractId = documents.find((d) => d.filename === "contract.pdf")?.id ?? "";
  });

  await test.step("3. ask a question: a search_documents step, then an answer citing handbook.md", async () => {
    await setScript(request, [
      {
        when: { last_message_contains: QUESTION },
        reply: { tool_calls: [{ name: "search_documents", args: { query: "annual leave days" } }] },
      },
      { when: { json_mode: false }, reply: { text: ANSWER } },
    ]);
    await page.getByRole("link", { name: "Chat" }).click();
    await page.getByLabel("Title", { exact: true }).fill("Leave");
    await page.getByRole("button", { name: "New thread" }).click();
    await page.getByRole("link", { name: "Leave", exact: true }).click();
    await expect(page).toHaveURL(/\/threads\/[0-9a-f-]+$/);

    await send(page, QUESTION);
    await expect(status).toHaveText("Done.", { timeout: RUN_TIMEOUT });
    const step = page.locator(".step").filter({ has: page.locator(".step-name", { hasText: "search_documents" }) });
    await expect(step).toHaveCount(1);
    // The real search ran and found something; the same query ranks the handbook first.
    await expect(step.locator(".step-summary")).toHaveText(/^search_documents: [1-9]\d* results?$/);
    expect((await search(request, "annual leave days")).results[0]?.filename).toBe("handbook.md");
    await expect(replies).toHaveText([ANSWER]);
    await expect(replies.first()).toContainText("(handbook.md, page 1)");
  });

  await test.step("4. ask for a file, approve it, and find it in .cache/e2e/out", async () => {
    const target = resolve(OUT, NOTE_PATH);
    rmSync(target, { force: true });
    await setScript(request, [
      {
        when: { last_message_contains: "Write the leave note" },
        reply: { tool_calls: [{ name: "write_file", args: { path: NOTE_PATH, content: NOTE } }] },
      },
      { when: { json_mode: false }, reply: { text: `Wrote ${NOTE_PATH}.` } },
    ]);
    await send(page, "Write the leave note to a file");
    const card = page.getByRole("region", { name: "Approval needed" });
    await expect(card).toBeVisible({ timeout: RUN_TIMEOUT });
    await expect(card.locator(".approval-path")).toHaveText(NOTE_PATH);
    expect(existsSync(target)).toBe(false);

    await card.getByRole("button", { name: "Approve" }).click();
    await expect(status).toHaveText("Done.", { timeout: RUN_TIMEOUT });
    await expect(page.locator(".step").filter({ hasText: "write_file" })).toHaveCount(1);
    await expect(replies.last()).toHaveText(`Wrote ${NOTE_PATH}.`);
    expect(readFileSync(target, "utf8")).toBe(NOTE);
  });

  await test.step("5. save an artifact, open it, and download it", async () => {
    await setScript(request, [
      {
        when: { last_message_contains: "Save a leave summary" },
        reply: { tool_calls: [{ name: "save_artifact", args: { title: REPORT_TITLE, content: REPORT } }] },
      },
      { when: { json_mode: false }, reply: { text: "Saved the summary." } },
    ]);
    await send(page, "Save a leave summary as an artifact");
    await expect(status).toHaveText("Done.", { timeout: RUN_TIMEOUT });
    await expect(replies.last()).toHaveText("Saved the summary.");

    await page.getByRole("link", { name: "Artifacts" }).click();
    await page.getByRole("link", { name: REPORT_TITLE }).click();
    await expect(page.getByRole("heading", { name: REPORT_TITLE }).first()).toBeVisible();
    await expect(page.locator(".artifact-content")).toContainText("Up to 5 days carried over");

    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("link", { name: "Download" }).click(),
    ]);
    expect(download.suggestedFilename()).toBe(`${REPORT_TITLE}.md`);
    expect(readFileSync(await download.path(), "utf8")).toBe(REPORT);
  });

  await test.step("6. delete contract.pdf: the graph and search return nothing from it", async () => {
    // Before the delete, both find it.
    const before = await graph(request, "Mira Patel");
    expect(before.relations.map((r) => [r.filename, r.type])).toEqual([["contract.pdf", "leads"]]);
    expect(before.entities.map((e) => e.name).sort()).toEqual(["Mira Patel", "Project Kestrel"]);
    expect((await search(request, CONTRACT_TEXT)).results.map((r) => r.filename)).toContain("contract.pdf");

    await page.getByRole("link", { name: "Documents" }).click();
    const row = page.getByRole("row", { name: /contract\.pdf/ });
    page.once("dialog", (dialog) => {
      expect(dialog.message()).toBe("Delete document contract.pdf?");
      void dialog.accept();
    });
    await row.getByRole("button", { name: "Delete contract.pdf" }).click();
    await expect(row).toHaveCount(0);
    await expect(page.getByRole("row", { name: /handbook\.md/ })).toBeVisible();
    await expect(page.getByRole("row", { name: /budget\.xlsx/ })).toBeVisible();

    const after = await graph(request, "Mira Patel");
    expect(after).toEqual({ entities: [], relations: [] });
    expect((await graph(request, "Project Kestrel")).relations).toEqual([]);
    for (const query of [CONTRACT_TEXT, "Halvorsen Instruments", "annual leave"]) {
      const results = (await search(request, query)).results;
      expect(results.filter((r) => r.filename === "contract.pdf" || r.document_id === contractId)).toEqual([]);
    }
    // The other documents are still found.
    expect((await search(request, "annual leave")).results.map((r) => r.filename)).toContain("handbook.md");
  });

  await test.step("7. delete the workspace: its upload folder is gone", async () => {
    const folder = resolve(UPLOADS, wid);
    expect(readdirSync(folder)).toHaveLength(2); // handbook.md and budget.xlsx

    await page.goto("/");
    page.once("dialog", (dialog) => {
      expect(dialog.message()).toBe(`Delete workspace ${WORKSPACE} and all its documents?`);
      void dialog.accept();
    });
    await page.getByRole("button", { name: `Delete ${WORKSPACE}` }).click();
    await expect(page.getByRole("link", { name: WORKSPACE })).toHaveCount(0);
    expect(existsSync(folder)).toBe(false);
    expect((await request.get(`${API}/workspaces/${wid}`)).status()).toBe(404);
    wid = "";
  });
});
