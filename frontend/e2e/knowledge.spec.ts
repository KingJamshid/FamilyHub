import { expect, test } from "@playwright/test";

// Memory and Vaults are two sections of one Knowledge page; the old addresses still work.

const unique = Date.now().toString(36);

test("knowledge page has memory and vaults", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Pat");
  await page.getByLabel("Email").fill(`e2e-knowledge-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill("correct horse battery staple");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Name", { exact: true }).fill("E2E Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Pat/ }),
  ).toBeVisible();

  await page.getByRole("link", { name: "Knowledge" }).click();
  await expect(page.getByRole("tab", { name: "Memory" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByLabel("New memory")).toBeVisible();

  await page.getByRole("tab", { name: "Vaults" }).click();
  await expect(page.getByText("Your files: documents Jarvis can search")).toBeVisible();
  await expect(page.getByLabel("New memory")).toHaveCount(0);

  // Old links land on the right section.
  await page.goto("/memory");
  await expect(page.getByRole("tab", { name: "Memory" })).toHaveAttribute("aria-selected", "true");
  await page.goto("/vaults");
  await expect(page.getByRole("tab", { name: "Vaults" })).toHaveAttribute("aria-selected", "true");
  expect(errors).toEqual([]);
});
