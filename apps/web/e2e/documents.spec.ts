import { execSync } from "node:child_process";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";

const ROOT = resolve(__dirname, "..", "..", "..");
const HANDBOOK = resolve(ROOT, "evals", "documents", "handbook.md");
const WORKSPACE = "E2E documents";

// The tests share one workspace and run in order.
test.describe.configure({ mode: "serial" });

let documentsUrl = "";

test.beforeAll(() => {
  execSync("yarn db:reset --test", { cwd: ROOT, stdio: "inherit" });
});

test("create a workspace and see it listed", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Name", { exact: true }).fill(WORKSPACE);
  await page.getByRole("button", { name: "Create" }).click();

  const link = page.getByRole("link", { name: WORKSPACE });
  await expect(link).toBeVisible();
  await link.click();
  await expect(page).toHaveURL(/\/w\/[0-9a-f-]+\/documents$/);
  await expect(page.getByRole("heading", { name: WORKSPACE })).toBeVisible();
  documentsUrl = page.url();
});

test("upload handbook.md and see it reach ready", async ({ page }) => {
  await page.goto(documentsUrl);
  await page.locator('input[type="file"]').setInputFiles(HANDBOOK);

  const row = page.getByRole("row", { name: /handbook\.md/ });
  await expect(row).toBeVisible();
  await expect(row.getByText("ready", { exact: true })).toBeVisible({ timeout: 60_000 });
  await expect(row.getByRole("cell").nth(2)).toHaveText("1");
});

test("upload an .exe and see unsupported_type", async ({ page }) => {
  await page.goto(documentsUrl);
  await expect(page.getByRole("row", { name: /handbook\.md/ })).toBeVisible();
  await page.locator('input[type="file"]').setInputFiles({
    name: "tool.exe",
    mimeType: "application/octet-stream",
    buffer: Buffer.from("MZ not really a program"),
  });

  await expect(page.getByRole("alert").filter({ hasText: "unsupported_type" })).toBeVisible();
  await expect(page.getByRole("row", { name: /tool\.exe/ })).toHaveCount(0);
});

test("delete the document and see the row disappear", async ({ page }) => {
  await page.goto(documentsUrl);
  const row = page.getByRole("row", { name: /handbook\.md/ });
  await expect(row).toBeVisible();

  page.once("dialog", (dialog) => {
    expect(dialog.message()).toBe("Delete document handbook.md?");
    void dialog.accept();
  });
  await row.getByRole("button", { name: "Delete handbook.md" }).click();
  await expect(row).toHaveCount(0);
  await expect(page.getByText("No documents yet.")).toBeVisible();
});

test("rename the workspace, then delete it after a confirm", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: `Rename ${WORKSPACE}` }).click();
  await page.getByLabel("New name").fill("E2E renamed");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("link", { name: "E2E renamed" })).toBeVisible();

  page.once("dialog", (dialog) => {
    expect(dialog.message()).toBe("Delete workspace E2E renamed and all its documents?");
    void dialog.accept();
  });
  await page.getByRole("button", { name: "Delete E2E renamed" }).click();
  await expect(page.getByRole("link", { name: "E2E renamed" })).toHaveCount(0);
  await expect(page.getByText("No workspaces yet.")).toBeVisible();
});
