import { expect, type Page, test } from "@playwright/test";

// The app on a small phone (an iPhone 13 mini's 375 x 812): the tab bar, the Ask Jarvis
// home, adding a task from the sheet, the week's day strip, More, and a dark appearance
// that stays with the person. Nothing may be wider than the screen.

const unique = Date.now().toString(36);
const password = "correct horse battery staple";

test.use({ viewport: { width: 375, height: 812 }, hasTouch: true });

async function fitsTheScreen(page: Page) {
  const width = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(width).toBeLessThanOrEqual(375);
}

test("the app works on a small phone", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Pat Example");
  await page.getByLabel("Email").fill(`e2e-phone-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Name", { exact: true }).fill("E2E Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();

  // Home: Jarvis's summary, the ask box and the tab bar.
  await expect(
    page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Pat\.$/ }),
  ).toBeVisible();
  const tabs = page.getByRole("navigation", { name: "Main" });
  await expect(tabs).toBeVisible();
  await expect(page.getByRole("link", { name: "0 tasks open" })).toBeVisible();
  await expect(page.getByLabel("Ask Jarvis", { exact: true })).toBeVisible();
  await fitsTheScreen(page);

  // Tasks: a "+" opens the sheet; one tap for when.
  await tabs.getByRole("link", { name: "Tasks" }).click();
  await expect(page.getByRole("button", { name: "Assigned to me" })).toBeVisible();
  await page.getByRole("button", { name: "Add a task" }).click();
  const sheet = page.getByRole("dialog", { name: "New task" });
  await sheet.getByLabel("What needs doing?").fill("Renew the car tax");
  await sheet.getByRole("button", { name: "Today" }).click();
  await sheet.getByRole("button", { name: "Add task" }).click();
  await expect(sheet).toBeHidden();
  await expect(page.getByText("Renew the car tax")).toBeVisible();
  await fitsTheScreen(page);

  // Home counts it and links to Tasks.
  await tabs.getByRole("link", { name: "Home" }).click();
  await expect(page.getByRole("link", { name: "1 task open, 1 due today" })).toBeVisible();
  await expect(page.getByRole("link", { name: /Renew the car tax Task$/ })).toBeVisible();

  // Week: a strip of days.
  await tabs.getByRole("link", { name: "Week" }).click();
  await expect(page.getByRole("tablist", { name: "Days" }).getByRole("tab")).toHaveCount(7);
  await expect(page.getByTestId("week-grid")).toBeHidden(); // the desktop grid
  await expect(page.getByText("Not planned yet")).toBeVisible(); // dinner
  await fitsTheScreen(page);

  // More: the rest, and Dark just for this person.
  await tabs.getByRole("link", { name: "More" }).click();
  await expect(page.getByRole("link", { name: "Inbox" })).toBeVisible();
  await page.getByRole("radio", { name: "Dark" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await fitsTheScreen(page);

  // Inbox: where suggestions come from, first.
  await page.getByRole("link", { name: "Inbox" }).click();
  await expect(page.getByRole("region", { name: "Where suggestions come from" })).toBeVisible();
  await fitsTheScreen(page);

  // Dark is remembered by the account, not just this browser.
  await page.evaluate(() => localStorage.removeItem("jarvis.appearance"));
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

  // Asking from Home opens the chat with the question sent.
  await tabs.getByRole("link", { name: "Home" }).click();
  await page.getByLabel("Ask Jarvis", { exact: true }).fill("What's on this weekend?");
  await page.getByRole("button", { name: "Ask" }).click();
  await expect(page).toHaveURL(/\/chat/);
  await expect(page.getByText("What's on this weekend?").first()).toBeVisible();
  expect(errors).toEqual([]);
});
