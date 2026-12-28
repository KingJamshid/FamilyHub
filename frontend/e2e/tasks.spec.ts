import { expect, test } from "@playwright/test";

const unique = Date.now().toString(36);

// Switching between views on the Tasks page shows one "add a task" form each time
// (old forms used to pile up: two elements shared a key).

test("switching task views doesn't pile up forms", async ({ page }) => {
  await page.goto("/register");
  await page.getByLabel("Your name").fill("Pat");
  await page.getByLabel("Email").fill(`e2e-tasks-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill("correct horse battery staple");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Name", { exact: true }).fill("E2E Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Pat/ }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("Child's name").fill("Kiddo");
  await page.getByRole("button", { name: "Add child" }).click();
  await expect(page.getByText(/Kiddo added/)).toBeVisible();
  await page.getByRole("link", { name: "Tasks", exact: true }).first().click();
  await expect(page.getByRole("heading", { name: "Assigned to me" })).toBeVisible();
  await expect(page.getByLabel("New task")).toHaveCount(0); // no list to add to here
  await page.getByRole("button", { name: "My tasks" }).click();
  await expect(page.getByLabel("New task")).toHaveCount(1);
  await page.getByRole("button", { name: "Kiddo", exact: true }).click();
  await expect(page.getByLabel("New task")).toHaveCount(1);
  await page.getByRole("button", { name: "Family jobs" }).click();
  await expect(page.getByLabel("New task")).toHaveCount(1);
  // And back again.
  await page.getByRole("button", { name: "Kiddo", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Kiddo's tasks" })).toBeVisible();
  await expect(page.getByLabel("New task")).toHaveCount(1);
  await expect(page.getByLabel("Assign to")).toHaveValue(/.+/); // pre-assigned to Kiddo
});
