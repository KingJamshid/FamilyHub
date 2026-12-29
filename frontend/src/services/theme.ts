/**
 * Light or dark: each person's own choice (saved on their account), applied to <html>.
 *
 * "system" follows the phone or computer, and changes with it. The choice is also kept in
 * this browser, so the right theme shows before the account has loaded (index.html).
 */

export type Appearance = "system" | "light" | "dark";

const KEY = "jarvis.appearance";
const media = () => window.matchMedia("(prefers-color-scheme: dark)");

function resolve(choice: Appearance): "light" | "dark" {
  return choice === "system" ? (media().matches ? "dark" : "light") : choice;
}

function paint(choice: Appearance): void {
  const theme = resolve(choice);
  document.documentElement.dataset.theme = theme;
  // The browser's own bars (and the iPhone status bar) match the page.
  const meta = document.querySelector('meta[name="theme-color"]');
  meta?.setAttribute("content", theme === "dark" ? "#0b1020" : "#ffffff");
}

let current: Appearance = "system";
let listening = false;

export function applyAppearance(choice: Appearance): void {
  current = choice;
  try {
    localStorage.setItem(KEY, choice);
  } catch {
    // private browsing: the account still remembers it
  }
  paint(choice);
  if (!listening) {
    listening = true;
    media().addEventListener("change", () => {
      if (current === "system") paint("system");
    });
  }
}

export function savedAppearance(): Appearance {
  try {
    const value = localStorage.getItem(KEY);
    if (value === "light" || value === "dark" || value === "system") return value;
  } catch {
    // fall through
  }
  return "system";
}
