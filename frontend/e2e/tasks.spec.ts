import { expect, test } from "@playwright/test";

const unique = Date.now().toString(36);

// Tasks: one "Add a task" button for every view, a task for several people, and editing
// who it's for and when it repeats.

test("a task for two people, then edited", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/register");
  await page.getByLabel("Your name").fill("Pat");
  await page.getByLabel("Email").fill(`e2e-tasks-${unique}@example.com`);
  await page.getByLabel(/^Password/).fill("correct horse battery staple");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Name", { exact: true }).fill("E2E Family");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening), Pat/ }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("Child's name").fill("Kiddo");
  await page.getByRole("button", { name: "Add child" }).click();
  await expect(page.getByText(/Kiddo added/)).toBeVisible();

  await page.getByRole("link", { name: "Tasks", exact: true }).first().click();
  await expect(page.getByRole("heading", { name: "Mine" })).toBeVisible();
  // Switching views keeps one add button (forms used to pile up).
  await page.getByRole("button", { name: "Kiddo", exact: true }).click();
  await page.getByRole("button", { name: "Family jobs" }).click();
  await page.getByRole("button", { name: "Mine" }).click();
  await expect(page.getByRole("button", { name: /^Add a task/ })).toHaveCount(1);

  // For me and Kiddo: one shared task.
  await page.getByRole("button", { name: "Add a task" }).click();
  const sheet = page.getByRole("dialog", { name: "New task" });
  await sheet.getByLabel("What needs doing?").fill("Walk the dog");
  const forWho = sheet.getByRole("group", { name: "For" });
  await expect(forWho.getByRole("button", { name: /Me/ })).toHaveAttribute("aria-pressed", "true");
  await forWho.getByRole("button", { name: /Kiddo/ }).click();
  await sheet.getByRole("button", { name: "Tomorrow" }).click();
  await sheet.getByRole("button", { name: "Add for 2 people" }).click();
  await expect(sheet).toBeHidden();
  const walk = page.getByTestId("task-item").filter({ hasText: "Walk the dog" });
  await expect(walk).toContainText("for Pat, Kiddo");

  // It's in Kiddo's tasks too.
  await page.getByRole("button", { name: "Kiddo", exact: true }).click();
  await expect(page.getByTestId("task-item").filter({ hasText: "Walk the dog" })).toBeVisible();

  // Edit: just Kiddo, every week.
  await page.getByRole("button", { name: "Edit “Walk the dog”" }).click();
  const editing = page.getByRole("dialog", { name: "Edit task" });
  await editing.getByRole("group", { name: "For" }).getByRole("button", { name: /Me/ }).click();
  await editing.getByLabel("Repeat").selectOption({ label: "Every week" });
  await editing.getByRole("button", { name: "Save", exact: true }).click();
  await expect(editing).toBeHidden();
  const edited = page.getByTestId("task-item").filter({ hasText: "Walk the dog" });
  await expect(edited).toContainText("for Kiddo");
  await expect(edited).toContainText("weekly");
  expect(errors).toEqual([]);
});
