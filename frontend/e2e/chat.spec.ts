import { expect, test } from "@playwright/test";

// Memory and chat in a real browser. "Remember that…" is handled without the AI model,
// so it's deterministic everywhere. The free-form question gets a real answer when a
// local model is configured, and the friendly "no model" reply in CI.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("remember something in chat and see it on the memory page", async ({ page }) => {
  test.setTimeout(180_000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Robin");
  await page.getByLabel("Email").fill(`e2e-chat-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("Chat Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Robin/ }),
  ).toBeVisible();

  // Add a family memory on the Memory page.
  await page.getByRole("link", { name: "Knowledge" }).click(); // Memory is the first section
  await page.getByLabel("New memory").fill("Our holiday is 18-25 July");
  await page.getByLabel("Who can see it").selectOption("family");
  await page.getByRole("button", { name: "Remember" }).click();
  await expect(
    page.getByTestId("memory-item").filter({ hasText: "Our holiday is 18-25 July" }),
  ).toBeVisible();

  // Save a memory from chat.
  await page.getByRole("link", { name: "Chat" }).click();
  await page.getByLabel("Message Jarvis").fill("Remember that the bins go out on Tuesday");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByTestId("assistant-message").last()).toContainText(
    "Got it. I'll remember that.",
  );

  // Ask a question: either a real (local model) answer or the no-model explanation.
  await page.getByLabel("Message Jarvis").fill("When is our holiday?");
  await page.getByRole("button", { name: "Send" }).click();
  // Wait for the reply to finish (the Send button returns), then check its text only.
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible({ timeout: 150_000 });
  const answer = page.getByTestId("assistant-text").last();
  await expect(answer).toContainText(/July|No local AI model|couldn't reach/);

  // Both memories are listed.
  await page.getByRole("link", { name: "Knowledge" }).click();
  await expect(
    page.getByTestId("memory-item").filter({ hasText: "The bins go out on Tuesday." }),
  ).toBeVisible();
  await expect(page.getByText("Something went wrong")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("chat fits the window: menu and message box stay visible", async ({ page }) => {
  // Narrow enough that the header's menu wraps onto two rows.
  await page.setViewportSize({ width: 900, height: 640 });
  await page.goto("/register");
  await page.getByLabel("Your name").fill("Ali");
  await page.getByLabel("Email").fill(`e2e-chat-fit-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Fit Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Ali/ }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Chat" }).click();

  // Enough messages to overflow ("Remember that…" replies don't need an AI model).
  for (let i = 1; i <= 14; i++) {
    await page.getByLabel("Message Jarvis").fill(`Remember that note number ${i} is important`);
    await page.getByRole("button", { name: "Send" }).click();
    await expect(page.getByTestId("assistant-message")).toHaveCount(i);
  }

  const viewport = page.viewportSize();
  const menu = await page.getByRole("link", { name: "Chat" }).boundingBox();
  const input = await page.getByLabel("Message Jarvis").boundingBox();
  expect(menu && menu.y >= 0).toBe(true);
  expect(input && viewport && input.y + input.height <= viewport.height).toBe(true);
  // Neither the page area nor the document scrolled; only the message list does.
  expect(await page.getByTestId("page-scroll").evaluate((el) => el.scrollTop)).toBe(0);
  // The page itself doesn't scroll; only the message list does.
  const pageScrolls = await page.evaluate(
    () => document.documentElement.scrollHeight > window.innerHeight + 1,
  );
  expect(pageScrolls).toBe(false);
});
