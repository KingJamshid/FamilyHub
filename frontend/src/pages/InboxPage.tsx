import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import FamilyProfileCard from "../components/FamilyProfile";
import EmailPanel from "../components/InboxEmail";
import LinkDomainsCard from "../components/LinkDomains";
import { Button, Card, ErrorText, Select, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import type { InboxItem, Member } from "../types/api";

const KIND_LABEL: Record<InboxItem["kind"], string> = {
  task: "To do",
  event: "Date",
  payment: "Payment",
  form: "Form",
  reply: "Reply",
  info: "Info",
};

function when(item: InboxItem): string | null {
  if (item.starts_at) {
    const start = new Date(item.starts_at);
    const day = start.toLocaleDateString(undefined, {
      weekday: "short",
      day: "numeric",
      month: "short",
    });
    return item.all_day
      ? `${day} (all day)`
      : `${day}, ${start.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  }
  if (item.due_on) {
    const due = new Date(`${item.due_on}T12:00:00`);
    return `by ${due.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}`;
  }
  return null;
}

function Suggestion({ item, adults }: { item: InboxItem; adults: Member[] }) {
  const queryClient = useQueryClient();
  const [assignee, setAssignee] = useState("");
  const [showEmail, setShowEmail] = useState(false);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["inbox"] });
  const accept = useMutation({
    mutationFn: (as: "task" | "event") =>
      jarvis.acceptInboxItem(item.id, as, as === "task" ? assignee || undefined : undefined),
    onSuccess: refresh,
  });
  const dismiss = useMutation({
    mutationFn: () => jarvis.dismissInboxItem(item.id),
    onSuccess: refresh,
  });
  const restore = useMutation({
    mutationFn: () => jarvis.restoreInboxItem(item.id),
    onSuccess: refresh,
  });
  const busy = accept.isPending || dismiss.isPending || restore.isPending;
  const dismissed = item.status === "dismissed";
  const timed = Boolean(item.starts_at) && !item.all_day;
  const date = when(item);

  return (
    <li className="space-y-2 py-4" data-testid="inbox-item">
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="rounded bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700">
          {KIND_LABEL[item.kind]}
        </span>
        <span className="font-medium">{item.title}</span>
        {date && <span className="text-sm text-slate-600">{date}</span>}
        {item.concerns && <span className="text-xs text-slate-500">for {item.concerns}</span>}
      </div>
      {item.details && <p className="text-sm text-slate-600">{item.details}</p>}
      <p className="text-xs text-slate-500">
        From {item.sender}: “{item.subject}”
        {item.source === "email" && (
          <>
            {" · "}
            <button
              type="button"
              className="text-indigo-600 underline"
              onClick={() => setShowEmail((v) => !v)}
            >
              {showEmail ? "Hide email" : "View email"}
            </button>
          </>
        )}
      </p>
      {showEmail && <EmailPanel itemId={item.id} />}
      {dismissed ? (
        <Button type="button" variant="secondary" disabled={busy} onClick={() => restore.mutate()}>
          Restore
        </Button>
      ) : (
        <div className="grid grid-cols-2 gap-2 md:flex md:flex-wrap md:items-end">
          <div className="col-span-2 md:w-44">
            <Select
              id={`assignee-${item.id}`}
              label="Task for"
              value={assignee}
              onChange={(e) => setAssignee(e.target.value)}
            >
              <option value="">Nobody yet</option>
              {adults.map((m) => (
                <option key={m.membership_id} value={m.membership_id}>
                  {m.display_name}
                </option>
              ))}
            </Select>
          </div>
          <Button
            type="button"
            className="h-11 md:h-auto"
            disabled={busy}
            onClick={() => accept.mutate("task")}
          >
            Add as task
          </Button>
          {timed && (
            <Button
              type="button"
              variant="secondary"
              className="h-11 md:h-auto"
              disabled={busy}
              onClick={() => accept.mutate("event")}
            >
              Add to calendar
            </Button>
          )}
          <Button
            type="button"
            variant="secondary"
            className="h-11 md:h-auto"
            disabled={busy}
            onClick={() => dismiss.mutate()}
          >
            Dismiss
          </Button>
        </div>
      )}
      <ErrorText error={accept.error ?? dismiss.error ?? restore.error} />
    </li>
  );
}

/** The family's Jarvis WhatsApp number, as an Inbox source (set up in Settings → Connections). */
function WhatsAppSource() {
  const setup = useQuery({ queryKey: ["whatsapp", "setup"], queryFn: jarvis.whatsappSetup });
  const data = setup.data;
  return (
    <Card title="WhatsApp">
      {!data?.number ? (
        <p className="text-sm text-slate-600">
          Set up Jarvis's WhatsApp number in Settings → Connections. Then messages you forward to
          Jarvis, and anything to do in the family group (once Jarvis is added to it), appear here
          as suggestions.
        </p>
      ) : (
        <div className="space-y-1 text-sm" data-testid="whatsapp-source">
          <p>
            <span className="font-medium">{data.number}</span> ·{" "}
            {data.state === "connected" ? "connected" : "not connected right now"}
          </p>
          <p className="text-xs text-slate-500">
            Forward a message to Jarvis and it suggests what needs doing. In the family group,
            Jarvis reads quietly and only answers when someone writes "Jarvis, ...". Messages from
            people who haven't linked their number to the family are ignored.
          </p>
        </div>
      )}
    </Card>
  );
}

function Sources() {
  const queryClient = useQueryClient();
  const sources = useQuery({ queryKey: ["inbox", "sources"], queryFn: jarvis.inboxSources });
  const toggle = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      jarvis.setInboxSource(id, enabled),
    onSuccess: (data) => queryClient.setQueryData(["inbox", "sources"], data),
  });
  const scan = useMutation({
    mutationFn: jarvis.scanInbox,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["inbox"] }),
  });
  const list = sources.data ?? [];

  return (
    <Card title="Family mailbox">
      {list.length === 0 ? (
        <p className="text-sm text-slate-600">
          Connect the family's Outlook mailbox in Settings → Connections, then switch scanning on
          here. Jarvis reads new emails every 20 minutes and suggests what needs doing. Nothing is
          added until a parent accepts it, and email text isn't kept, only what was found and a
          link.
        </p>
      ) : (
        <ul className="space-y-3">
          {list.map((s) => (
            <li key={s.connection_id} className="space-y-1 text-sm" data-testid="inbox-source">
              <div className="flex flex-wrap items-center gap-3">
                {s.mine ? (
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={s.enabled}
                      disabled={toggle.isPending}
                      onChange={(e) =>
                        toggle.mutate({ id: s.connection_id, enabled: e.target.checked })
                      }
                    />
                    <span>
                      Scan <span className="font-medium">{s.name}</span> for the family checklist
                    </span>
                  </label>
                ) : (
                  <span>
                    <span className="font-medium">{s.name}</span>{" "}
                    {s.enabled ? "is scanned for the family checklist" : "isn't being scanned"}
                  </span>
                )}
                {s.enabled && (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={scan.isPending}
                    onClick={() => scan.mutate(s.connection_id)}
                  >
                    {scan.isPending ? "Reading…" : "Scan now"}
                  </Button>
                )}
              </div>
              <p className="text-xs text-slate-500">
                Connected by {s.mine ? "you" : s.connected_by}
                {s.scanned_at && ` · last read ${new Date(s.scanned_at).toLocaleString()}`}
                {!s.mine && ` · only ${s.connected_by} can switch scanning on or off`}
              </p>
              {s.last_error && (
                <p className="text-xs text-amber-800">Last problem: {s.last_error}</p>
              )}
            </li>
          ))}
        </ul>
      )}
      {scan.data && (
        <p className="mt-2 text-sm text-slate-600" role="status">
          Read {scan.data.read} new email{scan.data.read === 1 ? "" : "s"}; {scan.data.suggested}{" "}
          new suggestion{scan.data.suggested === 1 ? "" : "s"}.
        </p>
      )}
      <ErrorText error={sources.error ?? toggle.error ?? scan.error} />
    </Card>
  );
}

/**
 * The phone's summary of where suggestions come from, with one button to read the
 * family email now (it's otherwise read every 20 minutes). Details and switches are
 * further down the page.
 */
function PhoneSources() {
  const queryClient = useQueryClient();
  const sources = useQuery({ queryKey: ["inbox", "sources"], queryFn: jarvis.inboxSources });
  const whatsapp = useQuery({ queryKey: ["whatsapp", "setup"], queryFn: jarvis.whatsappSetup });
  const enabled = (sources.data ?? []).filter((s) => s.enabled);
  const scan = useMutation({
    mutationFn: async () => {
      let read = 0;
      let suggested = 0;
      for (const s of enabled) {
        const result = await jarvis.scanInbox(s.connection_id);
        read += result.read;
        suggested += result.suggested;
      }
      return { read, suggested };
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["inbox"] }),
  });
  const last = enabled
    .map((s) => s.scanned_at)
    .filter((t): t is string => Boolean(t))
    .sort()
    .at(-1);
  const checked = last
    ? new Date(last).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : null;
  const live = whatsapp.data?.state === "connected";

  return (
    <section
      aria-label="Where suggestions come from"
      className="divide-y divide-slate-100 rounded-2xl bg-white shadow-sm md:hidden"
    >
      <div className="flex min-h-12 items-center gap-3 px-4 py-1.5">
        <span className="min-w-0 flex-1 text-[15px] text-slate-800">
          Family email
          <span className="text-slate-500">
            {enabled.length === 0
              ? " · not scanned"
              : scan.isPending
                ? " · reading…"
                : checked
                  ? ` · checked ${checked}`
                  : ""}
          </span>
        </span>
        {enabled.length > 0 && (
          <button
            type="button"
            aria-label="Check email now"
            disabled={scan.isPending}
            onClick={() => scan.mutate()}
            className="flex h-10 w-10 items-center justify-center rounded-full bg-indigo-50 text-indigo-600 disabled:opacity-50"
          >
            <svg
              width="20"
              height="20"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
              className={scan.isPending ? "animate-spin" : ""}
            >
              <path d="M21 12a9 9 0 1 1-3-6.7L21 8M21 3v5h-5" />
            </svg>
          </button>
        )}
      </div>
      <div className="flex min-h-12 items-center gap-3 px-4">
        <span className="flex-1 text-[15px] text-slate-800">WhatsApp</span>
        <span
          className={`flex items-center gap-1.5 text-sm font-medium ${live ? "text-green-700" : "text-slate-500"}`}
        >
          <span
            className={`h-2 w-2 rounded-full ${live ? "bg-green-500" : "bg-slate-400"}`}
            aria-hidden="true"
          />
          {whatsapp.data?.number ? (live ? "Live" : "Not connected") : "Not set up"}
        </span>
      </div>
      {scan.data && (
        <p className="px-4 py-2 text-sm text-slate-600" role="status">
          Read {scan.data.read} new email{scan.data.read === 1 ? "" : "s"}; {scan.data.suggested}{" "}
          new suggestion{scan.data.suggested === 1 ? "" : "s"}.
        </p>
      )}
      <ErrorText error={scan.error} />
    </section>
  );
}

type View = "suggested" | "dismissed";

export default function InboxPage() {
  const [view, setView] = useState<View>("suggested");
  const items = useQuery({
    queryKey: ["inbox", "items", view],
    queryFn: () => jarvis.inboxItems(view),
  });
  const members = useQuery({ queryKey: ["members"], queryFn: jarvis.listMembers });
  const adults = (members.data ?? []).filter((m) => !m.is_child && m.status === "active");
  const list = items.data ?? [];

  return (
    // On phones the suggestions come first; the mailbox details move down the page.
    <div className="flex flex-col gap-4 md:gap-6">
      <h1 className="text-[26px] font-bold tracking-tight text-slate-900 md:text-2xl md:font-semibold">
        Inbox
      </h1>
      <PhoneSources />
      <div className="order-last space-y-4 md:order-none md:space-y-6">
        <Sources />
        <WhatsAppSource />
      </div>
      <Card>
        <div className="mb-4 flex gap-2" role="tablist">
          {(["suggested", "dismissed"] as const).map((v) => (
            <button
              key={v}
              role="tab"
              aria-selected={view === v}
              onClick={() => setView(v)}
              className={`rounded-full px-3 py-1 text-sm ${
                view === v
                  ? "bg-slate-900 text-white"
                  : "bg-slate-100 text-slate-700 hover:bg-slate-200"
              }`}
            >
              {v === "suggested" ? "Suggested" : "Dismissed"}
            </button>
          ))}
        </div>
        {view === "dismissed" && (
          <p className="mb-2 text-sm text-slate-600">
            While something is dismissed, Jarvis skips it if it arrives again (a reminder, or the
            same email forwarded). Restore it to put it back on the list.
          </p>
        )}
        {items.isPending ? (
          <Spinner />
        ) : list.length === 0 ? (
          <p className="text-sm text-slate-500">
            {view === "suggested"
              ? "Nothing waiting. New suggestions appear here."
              : "Nothing has been dismissed."}
          </p>
        ) : (
          <ul className="divide-y divide-slate-100">
            {list.map((item) => (
              <Suggestion key={item.id} item={item} adults={adults} />
            ))}
          </ul>
        )}
        <ErrorText error={items.error} />
      </Card>
      <div className="order-last space-y-4 md:order-none md:space-y-6">
        <FamilyProfileCard />
        <LinkDomainsCard />
      </div>
    </div>
  );
}
