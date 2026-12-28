import { useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";

import { useAuth } from "../stores/auth";

function TenantSwitcher() {
  const { me, activeMembership, selectTenant } = useAuth();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  if (!me) return null;

  return (
    <select
      aria-label="Active family or organisation"
      className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm"
      value={activeMembership?.membership_id ?? ""}
      disabled={busy}
      onChange={(event) => {
        const value = event.target.value;
        if (value === "__new") {
          navigate("/select-tenant");
          return;
        }
        setBusy(true);
        void selectTenant(value)
          .then(() => navigate("/dashboard"))
          .finally(() => setBusy(false));
      }}
    >
      {!activeMembership && <option value="">Select…</option>}
      {me.memberships.map((m) => (
        <option key={m.membership_id} value={m.membership_id}>
          {m.tenant_name}
        </option>
      ))}
      <option value="__new">+ New or other…</option>
    </select>
  );
}

export default function Layout() {
  const { me, membership, signOut } = useAuth();
  const navigate = useNavigate();
  const isChild = Boolean(membership?.is_child);
  const fill = useLocation().pathname.startsWith("/chat");
  const isGuardian = (membership?.guardian_of.length ?? 0) > 0;
  // Parents review what Jarvis found in the family mailbox (ADR 0010).
  const canReview = !isChild && Boolean(membership?.permissions.includes("tasks.assign"));

  const nav = [
    { to: "/dashboard", label: isChild ? "Home" : "Dashboard" },
    { to: "/chat", label: "Chat" },
    { to: "/tasks", label: "Tasks" },
    { to: "/week", label: "This week" },
    ...(canReview ? [{ to: "/inbox", label: "Inbox" }] : []),
    ...(isGuardian ? [{ to: "/children", label: "Children" }] : []),
    ...(isChild ? [] : [{ to: "/family", label: "Members" }]),
    { to: "/memory", label: "Memory" },
    { to: "/vaults", label: "Vaults" },
    { to: "/integrations", label: "Connections" },
    ...(isChild ? [] : [{ to: "/settings", label: "Settings" }]),
  ];

  return (
    // Full-height column: the header stays put and only the page area scrolls, so pages
    // like Chat can fill exactly the space left whatever height the header wraps to.
    <div className="flex h-dvh flex-col bg-slate-50 font-sans text-slate-800">
      <header className="shrink-0 border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center gap-4 px-6 py-3">
          <span className="text-lg font-semibold text-indigo-700">Jarvis</span>
          <nav className="flex flex-wrap gap-1">
            {nav.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) =>
                  `rounded-md px-3 py-1.5 text-sm ${
                    isActive ? "bg-indigo-50 font-medium text-indigo-700" : "hover:bg-slate-100"
                  }`
                }
              >
                {item.label}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3">
            {!isChild && <TenantSwitcher />}
            <span className="hidden text-sm text-slate-500 sm:inline">{me?.user.display_name}</span>
            <button
              className="text-sm text-slate-500 hover:text-slate-800"
              onClick={() => void signOut().then(() => navigate("/login"))}
            >
              Sign out
            </button>
          </div>
        </div>
      </header>
      {/* Pages scroll here, under a fixed header. Chat instead fills exactly the space left
          (its message list scrolls), so it can never push the message box off-screen. */}
      <div
        className={`flex min-h-0 flex-1 flex-col ${fill ? "overflow-hidden" : "overflow-y-auto"}`}
        data-testid="page-scroll"
      >
        <main
          className={`mx-auto flex w-full max-w-5xl flex-1 flex-col px-6 py-8 ${fill ? "min-h-0" : ""}`}
        >
          <Outlet />
        </main>
      </div>
    </div>
  );
}
