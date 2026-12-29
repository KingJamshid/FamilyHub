import { expect, test } from "@playwright/test";

// The "This week" page: the week grid, and "Plan this week" opening a chat with the
// planning message ready to send (the chat itself is covered by backend tests).

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("this week page starts a planning chat", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Pat");
  await page.getByLabel("Email").fill(`e2e-week-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("E2E Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Pat/ }),
  ).toBeVisible();

  await page.getByRole("link", { name: "This week" }).click();
  await expect(page.getByRole("heading", { name: /^Week of / })).toBeVisible();
  await expect(page.getByText("No family calendar is connected")).toBeVisible();
  // No family group known yet: posting explains how to set it up.
  await expect(page.getByRole("button", { name: "Post to the family group" })).toBeDisabled();
  await expect(page.getByText(/add Jarvis's number to your family WhatsApp group/)).toBeVisible();

  const heading = (await page.getByRole("heading", { name: /^Week of / }).textContent()) ?? "";
  await page.getByRole("button", { name: "Next week" }).click();
  await expect(page.getByRole("heading", { name: /^Week of / })).not.toHaveText(heading);

  await page.getByRole("button", { name: "Plan this week with Jarvis" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByLabel("Message Jarvis")).toHaveValue(/^Let's plan the week/);
  expect(errors).toEqual([]);
});
