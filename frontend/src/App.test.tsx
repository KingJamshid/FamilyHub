import { QueryClient } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import AppProviders from "./AppProviders";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status });
}

const ME = {
  user: {
    id: "u1",
    email: "james@example.com",
    username: null,
    display_name: "James",
    timezone: "Europe/London",
    locale: "en-GB",
  },
  memberships: [
    {
      membership_id: "m1",
      tenant_id: "t1",
      tenant_name: "James Family",
      tenant_type: "family",
      role_key: "owner",
      role_name: "Owner",
    },
  ],
  active_tenant_id: "t1",
};

const MY_MEMBERSHIP = {
  membership_id: "m1",
  tenant_id: "t1",
  tenant_type: "family",
  role_key: "owner",
  is_owner: true,
  is_child: false,
  permissions: ["tenant.read", "tasks.assign"],
  guardian_of: [],
};

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // Same provider tree as main.tsx; only the router differs.
  return render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </AppProviders>,
  );
}

describe("App routing", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends anonymous visitors to the sign-in page", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(json(401, { error: { code: "UNAUTHENTICATED", message: "x" } }))),
    );
    renderAt("/dashboard");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it("restores a session and shows the dashboard for the active tenant", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url === "/api/v1/auth/refresh") {
          return Promise.resolve(
            json(200, { access_token: "t", token_type: "bearer", expires_in: 900 }),
          );
        }
        if (url === "/api/v1/auth/me") return Promise.resolve(json(200, ME));
        if (url === "/api/v1/tenants/current/me") return Promise.resolve(json(200, MY_MEMBERSHIP));
        return Promise.resolve(json(200, []));
      }),
    );
    renderAt("/dashboard");
    expect(await screen.findByText(/James\./)).toBeInTheDocument();
    expect(screen.getByText(/James Family · Owner/)).toBeInTheDocument();
  });

  it("asks a signed-in user without a tenant to create or choose one", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url === "/api/v1/auth/refresh") {
          return Promise.resolve(
            json(200, { access_token: "t", token_type: "bearer", expires_in: 900 }),
          );
        }
        return Promise.resolve(json(200, { ...ME, memberships: [], active_tenant_id: null }));
      }),
    );
    renderAt("/dashboard");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Choose where to work" })).toBeInTheDocument(),
    );
    expect(screen.getByRole("heading", { name: "Create your family" })).toBeInTheDocument();
  });
});
