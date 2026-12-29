import { type Page, expect, test } from "@playwright/test";

// The core family journey in a real browser: a parent signs up, creates a family, adds a
// child, pairs the child's device, assigns a chore; the child completes it; the parent
// approves it. Also guards against blank pages: every step asserts visible content.

const unique = Date.now().toString(36);
const parentEmail = `e2e-parent-${unique}@example.com`;
const password = "correct horse battery staple";

async function expectNoCrash(page: Page) {
  await expect(page.getByText("Something went wrong")).toHaveCount(0);
}

test("parent and child complete a chore together", async ({ browser }) => {
  const parentContext = await browser.newContext();
  const parent = await parentContext.newPage();
  const consoleErrors: string[] = [];
  parent.on("pageerror", (error) => consoleErrors.push(error.message));

  // Sign up and create a family.
  await parent.goto("/register");
  await parent.getByLabel("Your name").fill("Pat");
  await parent.getByLabel("Email").fill(parentEmail);
  await parent.getByLabel(/^Password/).fill(password);
  await parent.getByRole("button", { name: "Create account" }).click();
  await expect(parent.getByRole("heading", { name: "Choose where to work" })).toBeVisible();
  await parent.getByLabel("Name", { exact: true }).fill("E2E Family");
  await parent.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    parent.getByRole("heading", { name: /Good (morning|afternoon|evening), Pat/ }),
  ).toBeVisible();
  await expectNoCrash(parent);

  // Add a child and get a pairing code.
  await parent.getByRole("link", { name: "Settings" }).click(); // Family section: members
  await parent.getByLabel("Child's name").fill("Kiddo");
  await parent.getByRole("button", { name: "Add child" }).click();
  await expect(parent.getByText(/Kiddo added/)).toBeVisible();
  await parent.getByRole("button", { name: "Set up Kiddo's device" }).click();
  const code = (await parent.getByTestId("pairing-code").textContent())?.trim() ?? "";
  expect(code).toMatch(/^\d{6}$/);

  // Assign a chore: Tasks > People > Kiddo.
  await parent.getByRole("link", { name: "Tasks", exact: true }).first().click();
  await parent.getByRole("button", { name: "Kiddo", exact: true }).click();
  await expect(parent.getByRole("heading", { name: "Kiddo's tasks" })).toBeVisible();
  await parent.getByRole("button", { name: "Add a task for Kiddo" }).click();
  await parent.getByLabel("What needs doing?").fill("Tidy your room");
  await parent.getByRole("button", { name: "Add for Kiddo" }).click();
  await expect(parent.getByText("Tidy your room")).toBeVisible();

  // The child's device joins with the code and completes the chore.
  const childContext = await browser.newContext();
  const child = await childContext.newPage();
  child.on("pageerror", (error) => consoleErrors.push(error.message));
  await child.goto(`/pair?code=${code}`);
  await child.getByLabel(/Choose a PIN/).fill("4321");
  await child.getByRole("button", { name: "Join" }).click();
  await expect(child.getByRole("heading", { name: /Kiddo!/ })).toBeVisible();
  await expect(child.getByText("Tidy your room")).toBeVisible();
  await child.getByRole("button", { name: "Mark “Tidy your room” done" }).click();
  await expect(child.getByText("waiting for a check")).toBeVisible();
  await expectNoCrash(child);

  // The parent approves it.
  await parent.getByRole("link", { name: "Dashboard" }).click();
  const needsYou = parent.getByRole("region", { name: "Needs you" });
  await expect(needsYou).toContainText("Kiddo finished “Tidy your room”");
  await needsYou.getByRole("button", { name: "Approve" }).click();
  await expect(parent.getByText("Kiddo finished “Tidy your room”")).toHaveCount(0);

  // The child sees it done.
  await child.reload();
  await expect(child.getByText(/Nothing to do right now/)).toBeVisible();

  // Done tasks stay findable on the Tasks page, and can be reopened.
  await parent.getByRole("link", { name: "Tasks", exact: true }).first().click();
  await parent.getByRole("button", { name: "Kiddo", exact: true }).click();
  await parent.getByRole("button", { name: "Show done (1)" }).click();
  await expect(parent.getByText("Tidy your room")).toBeVisible();
  await parent.getByRole("button", { name: "Reopen" }).click();
  await expect(parent.getByRole("button", { name: /Show done/ })).toHaveCount(0);
  await expect(parent.getByRole("button", { name: "Done", exact: true })).toBeVisible();

  expect(consoleErrors).toEqual([]);
  await parentContext.close();
  await childContext.close();
});

test("signed-out visitors land on sign in", async ({ page }) => {
  await page.goto("/dashboard");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await expect(page.getByRole("link", { name: /joining my family/ })).toBeVisible();
});
