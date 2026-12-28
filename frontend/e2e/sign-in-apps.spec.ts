import { expect, test } from "@playwright/test";

// An owner sets up Outlook sign-in from the Connections page (no server file to edit):
// the form shows the redirect address to register, and once saved, "Connect Outlook"
// appears. The secret is never shown again.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("set up Outlook sign-in on the Connections page", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Lee");
  await page.getByLabel("Email").fill(`e2e-apps-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("Apps Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Lee/ }),
  ).toBeVisible();

  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("tab", { name: "Connections" }).click();
  await expect(page.getByText("Set up Microsoft sign-in (once)")).toBeVisible();
  await expect(page.getByTestId("redirect-uri").first()).toContainText(
    "/api/v1/integrations/microsoft/callback",
  );
  await expect(page.getByRole("button", { name: "Connect Outlook" })).toHaveCount(0);

  await page.locator("#microsoft-client-id").fill("00000000-1111-2222-3333-444444444444");
  await page.locator("#microsoft-client-secret").fill("e2e-secret-value-not-real");
  await page.getByRole("button", { name: "Save" }).first().click();

  await expect(page.getByRole("button", { name: "Connect Outlook" })).toBeVisible();
  await expect(page.getByText("Using the family's own Microsoft app")).toBeVisible();
  await expect(page.getByText("e2e-secret-value-not-real")).toHaveCount(0);
  expect(errors).toEqual([]);
});
