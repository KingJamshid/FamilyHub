import { expect, test } from "@playwright/test";

// A screen in the house: it shows a code, a grown-up adds it in Settings, then it shows
// the family's day and ticks off family jobs. Removing it sends it back to a code.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test("a kitchen screen is added with a code and shows the family's day", async ({ browser }) => {
  const errors: string[] = [];
  const parentContext = await browser.newContext();
  const parent = await parentContext.newPage();
  parent.on("pageerror", (error) => errors.push(error.message));
  await parent.goto("/register");
  await parent.getByLabel("Your name").fill("Pat");
  await parent.getByLabel("Email").fill(`e2e-screen-${unique}@example.com`);
  await parent.getByLabel(/^Password/).fill(password);
  await parent.getByRole("button", { name: "Create account" }).click();
  await parent.getByLabel("Name", { exact: true }).fill("E2E Family");
  await parent.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    parent.getByRole("heading", { name: /Good (morning|afternoon|evening), Pat/ }),
  ).toBeVisible();

  // A family job for the screen to show.
  await parent.getByRole("link", { name: "Tasks", exact: true }).first().click();
  await parent.getByRole("button", { name: "Family jobs" }).click();
  await parent.getByRole("button", { name: "Add a task" }).click();
  const sheet = parent.getByRole("dialog", { name: "New task" });
  await sheet.getByLabel("What needs doing?").fill("Feed the cat");
  await sheet.getByRole("button", { name: /^Add/ }).last().click();
  await expect(sheet).toBeHidden();

  // The screen: no one signed in, it shows a code.
  const screenContext = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const wall = await screenContext.newPage();
  wall.on("pageerror", (error) => errors.push(error.message));
  await wall.goto("/screen");
  await expect(wall.getByText("Add this screen to your family")).toBeVisible();
  await expect(wall.getByTestId("screen-code")).toHaveText(/^\d{3} \d{3}$/);
  const code = (await wall.getByTestId("screen-code").textContent())?.replace(/\s/g, "") ?? "";
  expect(code).toMatch(/^\d{6}$/);

  // The grown-up adds it.
  await parent.getByRole("link", { name: "Settings" }).click();
  await parent.getByLabel("Code on the screen").fill(code);
  await parent.getByLabel("Call it").fill("Kitchen");
  await parent.getByRole("button", { name: "Add screen" }).click();
  await expect(parent.getByText("Added “Kitchen”")).toBeVisible();

  // The screen is signed in as its own member and opens the kitchen board, menu and all.
  await expect(wall).toHaveURL(/\/dashboard$/, { timeout: 15_000 });
  await expect(wall.getByRole("region", { name: "Next" })).toBeVisible();
  await expect(wall.getByRole("region", { name: "Dinner tonight" })).toBeVisible();
  const jobs = wall.getByRole("region", { name: "Family jobs" });
  await jobs.getByRole("button", { name: /Feed the cat/ }).click();
  await expect(jobs.getByRole("button", { name: /Feed the cat/ })).toBeDisabled();
  const width = await wall.evaluate(() => document.documentElement.scrollWidth);
  expect(width).toBeLessThanOrEqual(1280);
  // "Add to Home Screen" from the board starts there.
  await expect(wall.locator('link[rel="manifest"]')).toHaveAttribute("href", "/screen.webmanifest");

  // The rest of the app is a tap away.
  await wall.getByRole("link", { name: "Tasks", exact: true }).first().click();
  // The Kitchen has no tasks of its own: everyone's, including the job it ticked.
  await expect(wall.getByRole("heading", { name: "Everyone" })).toBeVisible();
  await expect(wall.getByRole("button", { name: "Show done (1)" })).toBeVisible(); // Feed the cat
  // No "Kitchen" item: its Dashboard is the board, and there's no "Mine".
  await expect(wall.getByRole("link", { name: "Kitchen" })).toHaveCount(0);
  await expect(wall.getByRole("button", { name: "Mine" })).toHaveCount(0);
  await wall.getByRole("link", { name: "Dashboard" }).click();
  await expect(wall.getByRole("region", { name: "Family jobs" })).toBeVisible();

  // Removing it signs it out: back to a code, not a password.
  await parent.getByRole("button", { name: "Remove Kitchen" }).click();
  await expect(parent.getByRole("button", { name: "Remove Kitchen" })).toHaveCount(0);
  await wall.reload();
  await expect(wall.getByText("Add this screen to your family")).toBeVisible({ timeout: 15_000 });

  expect(errors).toEqual([]);
  await parentContext.close();
  await screenContext.close();
});
