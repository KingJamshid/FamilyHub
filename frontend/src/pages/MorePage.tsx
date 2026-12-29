import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router";

import AppearanceChoice from "../components/Appearance";
import { TenantSwitcher } from "../components/Layout";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? "")
    .join("");
}

function Chevron() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.5"
      strokeLinecap="round"
      aria-hidden="true"
      className="text-slate-400"
    >
      <path d="M9 6l6 6-6 6" />
    </svg>
  );
}

function Row({ to, children, note }: { to: string; children: ReactNode; note?: ReactNode }) {
  return (
    <Link
      to={to}
      className="flex h-12 items-center justify-between gap-3 border-b border-slate-100 px-4 text-base text-slate-900 last:border-0"
    >
      <span className="flex-1">{children}</span>
      {note}
      <Chevron />
    </Link>
  );
}

function Group({ label, children }: { label?: string; children: ReactNode }) {
  return (
    <div className="space-y-1.5">
      {label && (
        <h2 className="px-1 text-xs font-semibold tracking-wide text-slate-500 uppercase">
          {label}
        </h2>
      )}
      <nav aria-label={label} className="overflow-hidden rounded-2xl bg-white shadow-sm">
        {children}
      </nav>
    </div>
  );
}

/** Whether this is an iPhone browser tab rather than the Home Screen app. */
function couldInstall(): boolean {
  const standalone =
    window.matchMedia("(display-mode: standalone)").matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true;
  return !standalone && /iPhone|iPad/.test(navigator.userAgent);
}

/** The phone's "More": you, the family, the less-used pages and settings. */
export default function MorePage() {
  const { me, membership, activeMembership, signOut } = useAuth();
  const navigate = useNavigate();
  const isChild = Boolean(membership?.is_child);
  const canReview = !isChild && Boolean(membership?.permissions.includes("tasks.assign"));
  const inbox = useQuery({
    queryKey: ["inbox", "items", "suggested"],
    queryFn: () => jarvis.inboxItems(),
    enabled: canReview,
  });
  const cards = useQuery({ queryKey: ["documents", "cards"], queryFn: jarvis.documentCards });
  const toCheck = (cards.data?.cards ?? []).filter((c) => c.status === "suggested").length;
  const suggestions = inbox.data?.length ?? 0;
  const name = me?.user.display_name ?? "";

  return (
    <div className="space-y-4">
      <h1 className="text-[26px] font-bold tracking-tight text-slate-900">More</h1>

      <section
        aria-label="You"
        className="flex items-center gap-3 rounded-2xl bg-white p-3 shadow-sm"
      >
        <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-indigo-600 text-sm font-semibold text-white">
          {initials(name)}
        </span>
        <div className="min-w-0 flex-1">
          <p className="truncate text-base font-semibold text-slate-900">{name}</p>
          <p className="truncate text-sm text-slate-500">
            {activeMembership?.tenant_name} · {activeMembership?.role_name}
          </p>
        </div>
        {!isChild && <TenantSwitcher className="max-w-[7.5rem]" />}
      </section>

      <Group>
        {canReview && (
          <Row
            to="/inbox"
            note={
              suggestions > 0 && (
                <span className="flex h-6 min-w-6 items-center justify-center rounded-full bg-red-600 px-1.5 text-xs font-semibold text-white">
                  {suggestions}
                </span>
              )
            }
          >
            Inbox
          </Row>
        )}
        <Row
          to="/knowledge?section=documents"
          note={
            toCheck > 0 &&
            canReview && (
              <span className="text-sm font-medium text-amber-700">{toCheck} to check</span>
            )
          }
        >
          Documents
        </Row>
        <Row to="/knowledge?section=memory">Memory</Row>
        <Row to="/board">Kitchen board</Row>
        <Row to="/knowledge?section=vaults">Files</Row>
      </Group>

      <Group label="Settings">
        <div className="border-b border-slate-100 p-4">
          <AppearanceChoice />
        </div>
        {!isChild && (
          <>
            <Row to="/settings?section=family">Family and members</Row>
            <Row to="/settings?section=connections">Connections</Row>
            <Row to="/settings?section=assistant">Assistant, voice and notifications</Row>
            <Row to="/settings?section=advanced">Advanced</Row>
          </>
        )}
      </Group>

      {couldInstall() && (
        <section
          aria-label="Add to Home Screen"
          className="flex gap-3 rounded-2xl bg-indigo-50 p-4"
        >
          <svg
            width="22"
            height="22"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
            className="mt-0.5 shrink-0 text-indigo-600"
          >
            <rect x="6" y="2" width="12" height="20" rx="3" />
            <path d="M11 18h2" />
          </svg>
          <p className="text-sm leading-snug text-indigo-800">
            <b>Add Jarvis to your Home Screen</b> for full screen and notifications: in Safari tap
            Share, then Add to Home Screen.
          </p>
        </section>
      )}

      <button
        type="button"
        className="h-12 w-full rounded-2xl bg-white text-base font-medium text-red-600 shadow-sm"
        onClick={() => void signOut().then(() => navigate("/login"))}
      >
        Sign out
      </button>
    </div>
  );
}
