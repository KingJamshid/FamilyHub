import type { WeekPlan } from "../types/api";

/*
 * A screen in the house (the kitchen wall). It isn't a person's sign-in: it keeps its
 * own key, which opens only the /screen endpoints (the family's day and shared jobs).
 */

const KEY = "jarvis.screenKey";

export class ScreenSignedOut extends Error {}

export function savedKey(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function saveKey(key: string | null): void {
  try {
    if (key) localStorage.setItem(KEY, key);
    else localStorage.removeItem(KEY);
  } catch {
    // Private mode: the screen asks for a new code next time it loads.
  }
}

async function call<T>(path: string, init: RequestInit = {}, key?: string): Promise<T> {
  const headers: Record<string, string> = {};
  if (init.body) headers["Content-Type"] = "application/json";
  if (key) headers["X-Screen-Key"] = key;
  const response = await fetch(path, { ...init, headers, credentials: "omit" });
  if (response.status === 401 || response.status === 404 || response.status === 410) {
    throw new ScreenSignedOut();
  }
  if (!response.ok) throw new Error(`The screen couldn't reach Jarvis (${response.status}).`);
  return (await response.json()) as T;
}

export interface Pairing {
  code: string;
  secret: string;
  expires_at: string;
}

export const startPairing = () => call<Pairing>("/api/v1/screens/pairings", { method: "POST" });

export const claim = (secret: string) =>
  call<{ status: "waiting" | "ready"; key: string | null; name: string | null }>(
    "/api/v1/screens/pairings/claim",
    { method: "POST", body: JSON.stringify({ secret }) },
  );

export interface Job {
  id: string;
  title: string;
  done: boolean;
  people: string[];
  due_at: string | null;
}

export interface Board {
  screen_name: string;
  family_name: string;
  timezone: string;
  week: WeekPlan;
  next_week: WeekPlan;
  jobs: Job[];
}

export const board = (key: string) => call<Board>("/api/v1/screen/board", {}, key);

export const jobDone = (key: string, id: string) =>
  call<Job>(`/api/v1/screen/jobs/${encodeURIComponent(id)}/done`, { method: "POST" }, key);
