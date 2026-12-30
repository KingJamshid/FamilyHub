import { expect, test } from "@playwright/test";

// Settings: the family's time zone, set for everyone in one go.

const unique = Date.now().toString(36);

test("set UK time for the whole family", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/register");
  await page.getByLabel("Your name").fill("Pat");
  await page.getByLabel("Email").fill(`e2e-tz-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill("correct horse battery staple");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Name", { exact: true }).fill("E2E Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(page.getByRole("heading", { name: /Pat/ }).first()).toBeVisible();

  await page.goto("/settings?section=family");
  await page.getByLabel("Child's name").fill("Kiddo");
  await page.getByRole("button", { name: "Add child" }).click();
  await expect(page.getByText(/Kiddo added/)).toBeVisible();

  await page.locator("#family-zone").selectOption("Asia/Tokyo");
  await page.getByRole("button", { name: "Save time zone" }).click();
  await expect(page.getByText("Saved for everyone.")).toBeVisible();
  await page.reload();
  await expect(page.locator("#family-zone")).toHaveValue("Asia/Tokyo");
  await expect(page.locator("#my-zone")).toHaveValue("Asia/Tokyo"); // mine too

  await page.locator("#family-zone").selectOption("Europe/London");
  await page.getByRole("button", { name: "Save time zone" }).click();
  await expect(page.getByText("Saved for everyone.")).toBeVisible();
  await page.reload();
  await expect(page.locator("#my-zone")).toHaveValue("Europe/London");
  expect(errors).toEqual([]);
});
