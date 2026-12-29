import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";

import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";

export function TenantSwitcher({ className = "" }: { className?: string }) {
  const { me, activeMembership, selectTenant } = useAuth();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  if (!me) return null;

  return (
    <select
      aria-label="Active family or organisation"
      className={`rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm ${className}`}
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

const ICONS: Record<string, ReactNode> = {
  home: <path d="M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" />,
  chat: <path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z" />,
  week: (
    <>
      <rect x="3" y="5" width="18" height="16" rx="2" />
      <path d="M3 10h18M8 3v4M16 3v4" />
    </>
  ),
  tasks: (
    <>
      <rect x="4" y="4" width="16" height="16" rx="4" />
      <path d="M8.5 12l2.5 2.5 4.5-5" />
    </>
  ),
  more: (
    <>
      <circle cx="5" cy="12" r="1.5" />
      <circle cx="12" cy="12" r="1.5" />
      <circle cx="19" cy="12" r="1.5" />
    </>
  ),
};

/** The phone's tab bar: always under the thumb, above the iPhone's home bar. */
function TabBar({ attention }: { attention: boolean }) {
  const tabs = [
    { to: "/dashboard", label: "Home", icon: "home" },
    { to: "/chat", label: "Chat", icon: "chat" },
    { to: "/week", label: "Week", icon: "week" },
    { to: "/tasks", label: "Tasks", icon: "tasks" },
    { to: "/more", label: "More", icon: "more" },
  ];
  return (
    <nav
      aria-label="Main"
      className="pb-safe shrink-0 border-t border-slate-200 bg-white md:hidden"
    >
      <div className="flex justify-around pt-1.5 pb-1">
        {tabs.map((tab) => (
          <NavLink
            key={tab.to}
            to={tab.to}
            className={({ isActive }) =>
              `relative flex h-12 w-16 flex-col items-center justify-center gap-0.5 text-[10px] ${
                isActive ? "font-semibold text-indigo-600" : "font-medium text-slate-500"
              }`
            }
          >
            <svg
              width="24"
              height="24"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              {ICONS[tab.icon]}
            </svg>
            {tab.label}
            {tab.icon === "more" && attention && (
              <span
                className="absolute top-1 right-4 h-2.5 w-2.5 rounded-full border-2 border-white bg-red-600"
                aria-label="Something needs you"
              />
            )}
          </NavLink>
        ))}
      </div>
    </nav>
  );
}

export default function Layout() {
  const { me, membership, signOut } = useAuth();
  const navigate = useNavigate();
  const isChild = Boolean(membership?.is_child);
  const path = useLocation().pathname;
  // A screen in the house (the Kitchen): its dashboard is the kitchen board, which uses
  // the whole window under the menu, edge to edge.
  const board = Boolean(membership?.is_screen) && path.startsWith("/dashboard");
  const fill = path.startsWith("/chat") || board;
  // Parents review what Jarvis found in the family mailbox (ADR 0010).
  const canReview = !isChild && Boolean(membership?.permissions.includes("tasks.assign"));
  const inbox = useQuery({
    queryKey: ["inbox", "items", "suggested"],
    queryFn: () => jarvis.inboxItems(),
    enabled: canReview,
  });

  const nav = [
    { to: "/dashboard", label: isChild ? "Home" : "Dashboard" },
    { to: "/chat", label: "Chat" },
    { to: "/tasks", label: "Tasks" },
    { to: "/week", label: "This week" },
    ...(canReview ? [{ to: "/inbox", label: "Inbox" }] : []),
    { to: "/knowledge", label: "Knowledge" },
    ...(isChild ? [] : [{ to: "/settings", label: "Settings" }]),
  ];

  return (
    // Full-height column: the header (desktop) or tab bar (phone) stays put and only the
    // page area scrolls, so pages like Chat can fill exactly the space left.
    <div className="flex h-dvh flex-col bg-slate-50 font-sans text-slate-800">
      <header className="hidden shrink-0 border-b border-slate-200 bg-white md:block">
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
            <span className="hidden text-sm text-slate-500 xl:inline">{me?.user.display_name}</span>
            <button
              className="text-sm text-slate-500 hover:text-slate-800"
              onClick={() => void signOut().then(() => navigate("/login"))}
            >
              Sign out
            </button>
          </div>
        </div>
      </header>
      {/* Pages scroll here. Chat instead fills exactly the space left (its message list
          scrolls), so it can never push the message box off-screen. */}
      <div
        className={`pt-safe flex min-h-0 flex-1 flex-col md:pt-0 ${fill ? "overflow-hidden" : "overflow-y-auto"}`}
        data-testid="page-scroll"
      >
        <main
          className={
            board
              ? "flex min-h-0 w-full flex-1 flex-col"
              : `mx-auto flex w-full max-w-5xl flex-1 flex-col px-4 py-4 md:px-6 md:py-8 ${fill ? "min-h-0" : ""}`
          }
        >
          <Outlet />
        </main>
      </div>
      <TabBar attention={(inbox.data?.length ?? 0) > 0} />
    </div>
  );
}
