import { expect, test } from "@playwright/test";

// Settings shows WhatsApp linking and notifications, and a test message explains honestly
// why it couldn't be delivered for free when nothing is linked or switched on yet.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("test notification explains the free delivery options", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Kim");
  await page.getByLabel("Email").fill(`e2e-notify-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("Notify Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Kim/ }),
  ).toBeVisible();

  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("tab", { name: "Assistant" }).click();
  await expect(page.getByRole("heading", { name: "WhatsApp" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Reminders and notifications" })).toBeVisible();

  await page.getByRole("button", { name: "Send me a test" }).click();
  const result = page.getByTestId("test-result");
  await expect(result).toContainText("Couldn't reach you for free right now");
  await expect(result).toContainText(/Notifications: not (set up|turned on)/);
  expect(errors).toEqual([]);
});
