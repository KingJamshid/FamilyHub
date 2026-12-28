import { expect, test } from "@playwright/test";

// Parents get an Inbox page for reviewing what Jarvis finds in the family mailbox. With no
// mailbox connected yet, it explains how to start.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("the inbox explains how to connect the family mailbox", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Pat");
  await page.getByLabel("Email").fill(`e2e-inbox-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("Inbox Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Pat/ }),
  ).toBeVisible();

  await page.getByRole("link", { name: "Inbox" }).click();
  await expect(page.getByRole("heading", { name: "Family mailbox" })).toBeVisible();
  await expect(
    page.getByText("Connect the family's Outlook mailbox in Settings → Connections"),
  ).toBeVisible();
  await expect(page.getByText("Nothing waiting.")).toBeVisible();
  await page.getByRole("tab", { name: "Dismissed" }).click();
  await expect(page.getByText("Nothing has been dismissed.")).toBeVisible();
  expect(errors).toEqual([]);
});
