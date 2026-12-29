/*
 * A screen in the house (the kitchen iPad) signing in with a code. Once a grown-up
 * approves it, the screen is signed in as them (AuthProvider.signInScreen) and opens the
 * kitchen board. This device remembers it's a screen, so a signed-out page sends it back
 * to /screen for a new code rather than to a password sign-in.
 */

const SCREEN = "jarvis.screen";

export class ScreenSignedOut extends Error {}

export function isScreen(): boolean {
  try {
    return localStorage.getItem(SCREEN) === "1";
  } catch {
    return false;
  }
}

export function markScreen(): void {
  try {
    localStorage.setItem(SCREEN, "1");
  } catch {
    // Private mode: it asks for a password after a sign-out instead.
  }
}

export interface Pairing {
  code: string;
  secret: string;
  expires_at: string;
}

export async function startPairing(): Promise<Pairing> {
  const response = await fetch("/api/v1/screens/pairings", {
    method: "POST",
    credentials: "omit",
  });
  if (!response.ok) throw new Error(`The screen couldn't reach Jarvis (${response.status}).`);
  return (await response.json()) as Pairing;
}
