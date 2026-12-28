import { expect, test } from "@playwright/test";

// The Connections page in a real browser. Real calendar feeds and Microsoft sign-in need
// the internet, so this checks the page, its permission-aware form and link validation;
// the backend integration tests cover the connections themselves.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("connections page has family email and calendar cards and rejects bad links", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Sam");
  await page.getByLabel("Email").fill(`e2e-conn-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("Connected Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Sam/ }),
  ).toBeVisible();

  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("tab", { name: "Connections" }).click();
  await expect(page.getByRole("tab", { name: "Connections" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  // One email account and one calendar for the family, each on its own card.
  await expect(page.getByRole("heading", { name: "Email", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Calendar", exact: true })).toBeVisible();
  await expect(page.getByTestId("connection")).toHaveCount(0);
  await page.getByRole("tab", { name: "Calendar link" }).click();

  // Plain http (and anything that isn't webcal/https) is refused by the server.
  await page.getByLabel("Name", { exact: true }).fill("School");
  await page.getByLabel("Calendar link").fill("http://school.example.com/cal.ics");
  await page.getByRole("button", { name: "Add calendar" }).click();
  await expect(page.getByRole("alert")).toContainText("webcal:// or https://");
  await expect(page.getByTestId("connection")).toHaveCount(0);

  // MCP servers (Settings > Advanced): only public https addresses are accepted.
  await page.getByRole("tab", { name: "Advanced" }).click();
  await expect(page.getByRole("heading", { name: "Extra tools (MCP)" })).toBeVisible();
  await page.getByLabel("Server name").fill("Club tools");
  await page.getByLabel("Address (https://…)").fill("http://localhost:9000/mcp");
  await page.getByRole("button", { name: "Add server" }).click();
  await expect(page.getByRole("alert").last()).toContainText("must start with https://");

  // Coming back from Microsoft sign-in (the old address) shows the outcome in Settings.
  await page.goto("/integrations?microsoft=cancelled");
  await expect(page.getByRole("status")).toHaveText("Microsoft sign-in was cancelled.");
  expect(errors).toEqual([]);
});
