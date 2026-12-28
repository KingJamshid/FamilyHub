import { expect, test } from "@playwright/test";

// A personal access token made in Settings works against Jarvis's MCP server, and stops
// working the moment it's revoked.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("create, use and revoke an access token", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Robin");
  await page.getByLabel("Email").fill(`e2e-token-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("Token Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Robin/ }),
  ).toBeVisible();

  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("tab", { name: "Advanced" }).click();
  await expect(page.getByRole("heading", { name: "Use Jarvis from other AI apps" })).toBeVisible();
  await page.getByLabel("New token for").fill("Claude Desktop");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  const token = (await page.getByTestId("new-token").textContent())?.trim() ?? "";
  expect(token).toMatch(/^jv_/);

  const listTools = () =>
    page.request.post("/mcp", {
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/json, text/event-stream",
      },
      data: { jsonrpc: "2.0", id: 1, method: "tools/list", params: {} },
    });
  const listed = await listTools();
  expect(listed.status()).toBe(200);
  const names = ((await listed.json()) as { result: { tools: { name: string }[] } }).result.tools;
  expect(names.map((t) => t.name)).toContain("reminders_list");

  await page.getByRole("button", { name: "Revoke" }).click();
  await expect(page.getByText("Claude Desktop", { exact: true })).toHaveCount(0);
  expect((await listTools()).status()).toBe(401);
  expect(errors).toEqual([]);
});
