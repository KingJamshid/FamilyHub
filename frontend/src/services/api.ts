// Minimal API client.
//
// The access token is held in memory only (never localStorage), so page scripts that
// survive a reload can't steal it. The refresh token is an httpOnly cookie the browser
// sends only to /api/v1/auth; on a 401 we refresh once and retry.
//
// The frontend makes no access-control decisions. It renders what the server returns.

import type { ApiErrorBody, TokenResponse } from "../types/api";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

let accessToken: string | null = null;
let refreshInFlight: Promise<boolean> | null = null;
let onSessionExpired: (() => void) | null = null;

export function getAccessToken(): string | null {
  return accessToken;
}

/** Seconds until the access token expires (0 if unknown or expired). */
function secondsLeft(token: string): number {
  try {
    const payload = JSON.parse(
      atob(token.split(".")[1]?.replace(/-/g, "+").replace(/_/g, "/") ?? ""),
    ) as {
      exp?: number;
    };
    return payload.exp ? payload.exp - Date.now() / 1000 : 0;
  } catch {
    return 0;
  }
}

/** A token good for at least a minute, refreshing first if needed (for the WebSocket). */
export async function freshAccessToken(): Promise<string | null> {
  if (accessToken && secondsLeft(accessToken) > 60) return accessToken;
  return (await refreshAccessToken()) ? accessToken : null;
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

export function setSessionExpiredHandler(handler: (() => void) | null): void {
  onSessionExpired = handler;
}

async function toApiError(response: Response): Promise<ApiError> {
  try {
    const body = (await response.json()) as ApiErrorBody;
    return new ApiError(response.status, body.error.code, body.error.message);
  } catch {
    return new ApiError(response.status, "HTTP_ERROR", `Request failed (${response.status})`);
  }
}

/** Exchange the refresh cookie for a new access token. Concurrent callers share one call. */
export function refreshAccessToken(): Promise<boolean> {
  refreshInFlight ??= (async () => {
    try {
      const response = await fetch("/api/v1/auth/refresh", {
        method: "POST",
        credentials: "same-origin",
      });
      if (!response.ok) {
        accessToken = null;
        return false;
      }
      const body = (await response.json()) as TokenResponse;
      accessToken = body.access_token;
      return true;
    } catch {
      return false;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  /** Skip the automatic refresh-and-retry (used by auth endpoints themselves). */
  noRetry?: boolean;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const send = () => {
    const headers: Record<string, string> = {};
    if (accessToken) headers["Authorization"] = `Bearer ${accessToken}`;
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    return fetch(path, {
      method: options.method ?? "GET",
      headers,
      credentials: "same-origin",
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
  };

  let response = await send();
  if (response.status === 401 && !options.noRetry) {
    if (await refreshAccessToken()) {
      response = await send();
    } else {
      onSessionExpired?.();
    }
  }
  if (!response.ok) throw await toApiError(response);
  if (response.status === 204) return undefined as T; // callers type 204s as undefined
  return (await response.json()) as T;
}

function authHeaders(): Record<string, string> {
  return accessToken ? { Authorization: `Bearer ${accessToken}` } : {};
}

async function withAuthRetry(send: () => Promise<Response>): Promise<Response> {
  let response = await send();
  if (response.status === 401 && (await refreshAccessToken())) {
    response = await send();
  }
  if (!response.ok) throw await toApiError(response);
  return response;
}

/** Upload a file as multipart form data. */
export async function apiUpload<T>(path: string, file: File): Promise<T> {
  const response = await withAuthRetry(() => {
    const form = new FormData();
    form.append("file", file);
    return fetch(path, { method: "POST", headers: authHeaders(), body: form });
  });
  return (await response.json()) as T;
}

/** Download a protected file (the bearer token can't ride on a plain link). */
export async function apiDownload(path: string): Promise<Blob> {
  const response = await withAuthRetry(() => fetch(path, { headers: authHeaders() }));
  return response.blob();
}

/** POST multipart form data built by `fill` (for audio recordings and the like). */
export async function apiPostForm<T>(path: string, fill: (form: FormData) => void): Promise<T> {
  const response = await withAuthRetry(() => {
    const form = new FormData();
    fill(form);
    return fetch(path, { method: "POST", headers: authHeaders(), body: form });
  });
  return (await response.json()) as T;
}

/** POST JSON and receive binary data back (e.g. spoken audio). */
export async function apiPostForBlob(path: string, body: unknown): Promise<Blob> {
  const response = await withAuthRetry(() =>
    fetch(path, {
      method: "POST",
      headers: { ...authHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
  return response.blob();
}
