import { expect, test } from "@playwright/test";

// Add a reminder on the dashboard, see it listed, cancel it.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("add and cancel a reminder", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Rae");
  await page.getByLabel("Email").fill(`e2e-remind-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Remind Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Rae/ }),
  ).toBeVisible();

  await page.getByLabel("Reminder", { exact: true }).fill("Put the bins out");
  await page.getByLabel("Repeat").selectOption("weekly");
  await page.getByRole("button", { name: "Add reminder" }).click();
  const reminder = page.getByTestId("reminder").filter({ hasText: "Put the bins out" });
  await expect(reminder).toContainText("every week");

  await page.getByRole("button", { name: "Cancel reminder Put the bins out" }).click();
  await expect(reminder).toHaveCount(0);
  expect(errors).toEqual([]);
});
