import { expect, test } from "@playwright/test";

// The family's owner sets up Jarvis's WhatsApp number on the Connections page. Whether
// the bridge then reaches WhatsApp depends on the machine (Node.js, internet), so this
// checks the form, the number and that a status is shown, then removes it again.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("set up and remove the family's Jarvis WhatsApp number", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const digits = String(Date.now()).slice(-6);

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Mo");
  await page.getByLabel("Email").fill(`e2e-wa-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("WhatsApp Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Mo/ }),
  ).toBeVisible();

  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("tab", { name: "Connections" }).click();
  await expect(page.getByRole("heading", { name: "WhatsApp for Jarvis" })).toBeVisible();
  await expect(page.getByText("never your own number")).toBeVisible();

  await page.getByLabel("Jarvis's WhatsApp number").fill("07700 900000");
  await page.getByRole("button", { name: "Set up" }).click();
  await expect(page.getByRole("alert")).toContainText("international format");

  await page.getByLabel("Jarvis's WhatsApp number").fill(`+44 7700 ${digits}`);
  await page.getByRole("button", { name: "Set up" }).click();
  await expect(page.getByText(`+447700${digits}`)).toBeVisible();
  await expect(page.getByTestId("whatsapp-state")).not.toHaveText("");

  await page.getByRole("button", { name: "Remove" }).click();
  await expect(page.getByLabel("Jarvis's WhatsApp number")).toBeVisible();
  expect(errors).toEqual([]);
});
