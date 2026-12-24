import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiRequest, setAccessToken } from "./api";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("apiRequest", () => {
  beforeEach(() => setAccessToken(null));
  afterEach(() => vi.unstubAllGlobals());

  it("sends the in-memory access token as a bearer header", async () => {
    const fetchMock = vi.fn(() => Promise.resolve(json(200, { ok: true })));
    vi.stubGlobal("fetch", fetchMock);
    setAccessToken("abc");
    await apiRequest("/api/v1/vaults");
    const init = (fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1];
    expect((init.headers as Record<string, string>)["Authorization"]).toBe("Bearer abc");
  });

  it("refreshes once on 401 and retries with the new token", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json(401, { error: { code: "UNAUTHENTICATED", message: "x" } }))
      .mockResolvedValueOnce(
        json(200, { access_token: "fresh", token_type: "bearer", expires_in: 900 }),
      )
      .mockResolvedValueOnce(json(200, { value: 1 }));
    vi.stubGlobal("fetch", fetchMock);
    setAccessToken("stale");

    await expect(apiRequest<{ value: number }>("/api/v1/tenants")).resolves.toEqual({ value: 1 });
    expect(fetchMock.mock.calls[1]?.[0]).toBe("/api/v1/auth/refresh");
    const retry = (fetchMock.mock.calls[2] as unknown as [string, RequestInit])[1];
    expect((retry.headers as Record<string, string>)["Authorization"]).toBe("Bearer fresh");
  });

  it("surfaces structured API errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(json(403, { error: { code: "PERMISSION_DENIED", message: "Nope" } })),
      ),
    );
    const error = await apiRequest("/api/v1/roles").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 403, code: "PERMISSION_DENIED", message: "Nope" });
  });

  it("never persists tokens in web storage", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(json(200, { access_token: "t", token_type: "bearer", expires_in: 1 })),
      ),
    );
    setAccessToken("secret-token");
    await apiRequest("/api/v1/auth/me");
    expect(JSON.stringify({ ...localStorage })).not.toContain("secret-token");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("secret-token");
  });
});
