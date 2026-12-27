import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useSearchParams } from "react-router";

import { ConnectEmail, ConnectGoogle, ConnectICloud } from "../components/ConnectAccounts";
import DefaultCalendarCard from "../components/DefaultCalendar";
import { SignInAppSetup } from "../components/SignInApp";
import WhatsAppSetupCard from "../components/WhatsAppSetup";
import McpServersCard from "../components/McpServers";
import { Button, Card, ErrorText, Field, Select, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Connection, SignInApp } from "../types/api";

const GOOGLE_RESULT: Record<string, { text: string; good: boolean }> = {
  connected: { text: "Your Google account is connected.", good: true },
  cancelled: { text: "Google sign-in was cancelled.", good: false },
  error: { text: "Google sign-in didn't work. Please try again.", good: false },
};

const MICROSOFT_RESULT: Record<string, { text: string; good: boolean }> = {
  connected: { text: "Your Microsoft account is connected.", good: true },
  cancelled: { text: "Microsoft sign-in was cancelled.", good: false },
  error: { text: "Microsoft sign-in didn't work. Please try again.", good: false },
};

const KIND_LABELS: Record<Connection["kind"], string> = {
  ical: "Calendar link (read-only)",
  microsoft: "Outlook mail and calendar",
  caldav: "Calendar Jarvis can change",
  imap: "Email account",
  google: "Google Calendar",
};

function ConnectionRow({ connection }: { connection: Connection }) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const remove = useMutation({
    mutationFn: () => jarvis.removeConnection(connection.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["integrations"] }),
  });
  const kind = KIND_LABELS[connection.kind];
  const where = connection.details.calendars?.length
    ? ` · ${connection.details.calendars.join(", ")}`
    : connection.details.host
      ? ` · ${connection.details.host}`
      : "";

  return (
    <li className="flex items-start justify-between gap-3 py-3" data-testid="connection">
      <div>
        <p className="text-sm font-medium">{connection.display_name}</p>
        <p className="mt-0.5 text-xs text-slate-500">
          {kind}
          {where} · {connection.scope === "family" ? "Whole family" : "Just me"}
          {connection.status !== "active" && (
            <span className="ml-1 font-medium text-amber-700">· {connection.status}</span>
          )}
        </p>
        {connection.last_error && (
          <p className="mt-0.5 text-xs text-amber-700">{connection.last_error}</p>
        )}
      </div>
      {connection.can_manage &&
        (confirming ? (
          <div className="flex shrink-0 gap-2 text-sm">
            <button className="text-red-600 hover:underline" onClick={() => remove.mutate()}>
              Remove
            </button>
            <button className="text-slate-500 hover:underline" onClick={() => setConfirming(false)}>
              Keep
            </button>
          </div>
        ) : (
          <button
            className="shrink-0 text-sm text-red-600 hover:underline"
            onClick={() => setConfirming(true)}
            aria-label={`Remove ${connection.display_name}`}
          >
            Remove
          </button>
        ))}
    </li>
  );
}

function AddCalendarLink({ canShare }: { canShare: boolean }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [scope, setScope] = useState<"personal" | "family">("personal");
  const add = useMutation({
    mutationFn: () => jarvis.addCalendarLink(name.trim(), url.trim(), scope),
    onSuccess: () => {
      setName("");
      setUrl("");
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      void queryClient.invalidateQueries({ queryKey: ["calendar"] });
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    add.mutate();
  }

  return (
    <Card title="Add a calendar link">
      <p className="mb-4 text-sm text-slate-600">
        On an iPhone: Calendar → Calendars → (i) next to a calendar → turn on <b>Public Calendar</b>{" "}
        → Share Link. Paste the <code>webcal://</code> link here. Google and Outlook calendars have
        similar “secret address in iCal format” links.
      </p>
      <form className="space-y-3" onSubmit={onSubmit}>
        <Field
          id="calendar-name"
          label="Name"
          placeholder="e.g. Family, School, Work"
          value={name}
          onChange={(e) => setName(e.target.value)}
          required
        />
        <Field
          id="calendar-url"
          label="Calendar link"
          placeholder="webcal://…"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          required
        />
        <Select
          id="calendar-scope"
          label="Who can see it"
          value={scope}
          onChange={(e) => setScope(e.target.value as "personal" | "family")}
        >
          <option value="personal">Just me</option>
          {canShare && <option value="family">Whole family</option>}
        </Select>
        <ErrorText error={add.error} />
        <Button type="submit" disabled={add.isPending || !name.trim() || !url.trim()}>
          Add calendar
        </Button>
      </form>
    </Card>
  );
}

function ConnectMicrosoft({ connected, app }: { connected: boolean; app: SignInApp | undefined }) {
  const ready = Boolean(app?.ready);
  const start = useMutation({
    mutationFn: jarvis.startMicrosoft,
    onSuccess: ({ authorize_url }) => window.location.assign(authorize_url),
  });
  return (
    <Card title="Outlook email and calendar">
      <p className="mb-4 text-sm text-slate-600">
        For Outlook.com, Hotmail and Microsoft 365 accounts. Jarvis can search and read your email,
        write drafts and manage your calendar. It always asks you to confirm before sending an email
        or adding, changing or deleting an event. Only you can use your account.
      </p>
      {app && <SignInAppSetup app={app} />}
      {ready && (
        <>
          <ErrorText error={start.error} />
          <Button onClick={() => start.mutate()} disabled={start.isPending}>
            {connected ? "Reconnect Microsoft" : "Connect Microsoft"}
          </Button>
        </>
      )}
    </Card>
  );
}

function Upcoming() {
  const events = useQuery({ queryKey: ["calendar"], queryFn: () => jarvis.calendarText(7) });
  return (
    <Card title="Next 7 days">
      {events.isPending ? (
        <Spinner />
      ) : (
        <pre className="whitespace-pre-wrap font-sans text-sm text-slate-700">
          {events.data?.text}
        </pre>
      )}
      <ErrorText error={events.error} />
    </Card>
  );
}

export default function IntegrationsPage() {
  const { membership } = useAuth();
  const [params] = useSearchParams();
  const permissions = new Set(membership?.permissions ?? []);
  const isChild = Boolean(membership?.is_child);
  const connections = useQuery({ queryKey: ["integrations"], queryFn: jarvis.listConnections });
  const available = useQuery({
    queryKey: ["integrations", "available"],
    queryFn: jarvis.integrationAvailability,
  });
  const result =
    MICROSOFT_RESULT[params.get("microsoft") ?? ""] ?? GOOGLE_RESULT[params.get("google") ?? ""];
  const apps = useQuery({ queryKey: ["integrations", "apps"], queryFn: jarvis.signInApps });
  const app = (provider: SignInApp["provider"]) => apps.data?.find((a) => a.provider === provider);
  const mine = connections.data ?? [];
  const hasMicrosoft = mine.some((c) => c.kind === "microsoft" && c.scope === "personal");

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold text-slate-900">Connections</h1>
      {result && (
        <p
          role="status"
          className={`rounded-lg px-4 py-2 text-sm ${
            result.good ? "bg-green-50 text-green-800" : "bg-amber-50 text-amber-900"
          }`}
        >
          {result.text}
        </p>
      )}
      {available.data && !available.data.encryption && (
        <p className="rounded-lg bg-amber-50 px-4 py-2 text-sm text-amber-900">
          Connections are switched off until an encryption key is set (INTEGRATION_ENCRYPTION_KEYS).
          See Documents/PREREQUISITES.md.
        </p>
      )}

      <Card title="Connected">
        {connections.isPending ? (
          <Spinner />
        ) : mine.length === 0 ? (
          <p className="text-sm text-slate-500">Nothing is connected yet.</p>
        ) : (
          <ul className="divide-y divide-slate-100">
            {mine.map((c) => (
              <ConnectionRow key={c.id} connection={c} />
            ))}
          </ul>
        )}
        <ErrorText error={connections.error} />
      </Card>

      {permissions.has("calendar.read") && mine.length > 0 && <Upcoming />}
      {!isChild && permissions.has("calendar.write") && <DefaultCalendarCard />}
      {!isChild && <WhatsAppSetupCard />}

      {!isChild && available.data?.encryption && (
        <div className="grid gap-6 md:grid-cols-2">
          {permissions.has("calendar.read") && (
            <AddCalendarLink canShare={permissions.has("admin.integrations")} />
          )}
          {permissions.has("email.read") && (
            <ConnectMicrosoft connected={hasMicrosoft} app={app("microsoft")} />
          )}
          {permissions.has("calendar.read") && <ConnectICloud />}
          {permissions.has("email.read") && <ConnectEmail />}
          {permissions.has("calendar.read") && (
            <ConnectGoogle connected={mine.some((c) => c.kind === "google")} app={app("google")} />
          )}
        </div>
      )}

      {available.data?.encryption && <McpServersCard />}
    </div>
  );
}
