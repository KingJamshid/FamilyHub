import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { useSearchParams } from "react-router";

import {
  AddCalendarLink,
  ConnectEmail,
  ConnectGoogle,
  ConnectICloud,
  ConnectMicrosoft,
} from "../components/ConnectAccounts";
import DefaultCalendar from "../components/DefaultCalendar";
import WhatsAppSetupCard from "../components/WhatsAppSetup";
import McpServersCard from "../components/McpServers";
import { Card, ErrorText, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Connection, FamilyAccounts, SignInApp } from "../types/api";

const GOOGLE_RESULT: Record<string, { text: string; good: boolean }> = {
  connected: { text: "The family's Google account is connected.", good: true },
  cancelled: { text: "Google sign-in was cancelled.", good: false },
  error: { text: "Google sign-in didn't work. Please try again.", good: false },
};

const MICROSOFT_RESULT: Record<string, { text: string; good: boolean }> = {
  connected: { text: "The family's Outlook account is connected.", good: true },
  cancelled: { text: "Microsoft sign-in was cancelled.", good: false },
  error: { text: "Microsoft sign-in didn't work. Please try again.", good: false },
};

const KIND_LABELS: Record<Connection["kind"], string> = {
  ical: "Calendar link (read-only)",
  microsoft: "Outlook mail and calendar",
  caldav: "iCloud calendar",
  imap: "Email account",
  google: "Google Calendar",
};

function ConnectionRow({ connection, note }: { connection: Connection; note?: string }) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const remove = useMutation({
    mutationFn: () => jarvis.removeConnection(connection.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      void queryClient.invalidateQueries({ queryKey: ["calendar"] });
    },
  });
  const where = connection.details.host ? ` · ${connection.details.host}` : "";

  return (
    <div className="flex items-start justify-between gap-3" data-testid="connection">
      <div>
        <p className="text-sm font-medium">{connection.display_name}</p>
        <p className="mt-0.5 text-xs text-slate-500">
          {KIND_LABELS[connection.kind]}
          {where}
          {note && ` · ${note}`}
          {connection.status !== "active" && (
            <span className="ml-1 font-medium text-amber-700">· {connection.status}</span>
          )}
        </p>
        {connection.last_error && (
          <p className="mt-0.5 text-xs text-amber-700">{connection.last_error}</p>
        )}
        <ErrorText error={remove.error} />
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
    </div>
  );
}

/** Pick one way of connecting, then show its form. */
function Choices({ options }: { options: { key: string; label: string; body: ReactNode }[] }) {
  const [chosen, setChosen] = useState(options[0]?.key);
  const current = options.find((o) => o.key === chosen) ?? options[0];
  return (
    <div>
      <div className="mb-4 flex flex-wrap gap-2" role="tablist">
        {options.map((o) => (
          <button
            key={o.key}
            role="tab"
            aria-selected={o.key === current?.key}
            onClick={() => setChosen(o.key)}
            className={`rounded-full px-3 py-1 text-sm ${
              o.key === current?.key
                ? "bg-slate-900 text-white"
                : "bg-slate-100 text-slate-700 hover:bg-slate-200"
            }`}
          >
            {o.label}
          </button>
        ))}
      </div>
      {current?.body}
    </div>
  );
}

interface CardProps {
  family: FamilyAccounts;
  connections: Connection[];
  canConnect: boolean;
  app: (provider: SignInApp["provider"]) => SignInApp | undefined;
}

function EmailCard({ family, connections, canConnect, app }: CardProps) {
  const email = connections.find((c) => c.id === family.email?.id);
  return (
    <Card title="Email">
      <p className="mb-4 text-sm text-slate-600">
        The family's mailbox. Everyone can ask Jarvis about it; parents can also draft and send
        (Jarvis always asks first). The Inbox page scans it for things to do.
      </p>
      {email ? (
        <ConnectionRow connection={email} />
      ) : canConnect ? (
        <Choices
          options={[
            {
              key: "outlook",
              label: "Outlook",
              body: <ConnectMicrosoft connected={false} app={app("microsoft")} />,
            },
            { key: "other", label: "Gmail, iCloud, other", body: <ConnectEmail /> },
          ]}
        />
      ) : (
        <p className="text-sm text-slate-500">No family email is connected yet.</p>
      )}
    </Card>
  );
}

function FamilyCalendars({ family }: { family: FamilyAccounts }) {
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: jarvis.setFamilyAccounts,
    onSuccess: (data) => {
      queryClient.setQueryData(["integrations", "family"], data);
      void queryClient.invalidateQueries({ queryKey: ["calendar"] });
    },
  });
  if (family.calendars.length < 2) return null;
  const included = family.calendars.filter((c) => c.included).map((c) => c.key);

  function toggle(key: string, on: boolean) {
    const next = on ? [...included, key] : included.filter((k) => k !== key);
    if (next.length > 0) save.mutate({ calendars: next });
  }

  return (
    <div className="mt-5 border-t border-slate-100 pt-4">
      <h3 className="text-sm font-medium text-slate-800">Which calendars are the family's</h3>
      <p className="mb-3 mt-1 text-xs text-slate-500">
        Jarvis only uses the ticked ones, for everyone in the family.
      </p>
      <fieldset className="space-y-2" disabled={!family.can_manage || save.isPending}>
        {family.calendars.map((c) => (
          <label key={c.key} className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={c.included}
              onChange={(e) => toggle(c.key, e.target.checked)}
            />
            {c.name}
          </label>
        ))}
      </fieldset>
      <ErrorText error={save.error} />
    </div>
  );
}

function CalendarAccountChoice({ family }: { family: FamilyAccounts }) {
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: (id: string) => jarvis.setFamilyAccounts({ calendar: id }),
    onSuccess: (data) => {
      queryClient.setQueryData(["integrations", "family"], data);
      void queryClient.invalidateQueries({ queryKey: ["calendar"] });
    },
  });
  if (family.calendar_options.length < 2 || !family.can_manage) return null;
  return (
    <fieldset className="mb-4 space-y-2" disabled={save.isPending}>
      <legend className="mb-1 text-xs text-slate-500">Use as the family calendar:</legend>
      {family.calendar_options.map((o) => (
        <label key={o.id} className="flex items-center gap-2 text-sm">
          <input
            type="radio"
            name="family-calendar"
            checked={o.id === family.calendar?.id}
            onChange={() => save.mutate(o.id)}
          />
          {o.name} <span className="text-xs text-slate-500">{KIND_LABELS[o.kind]}</span>
        </label>
      ))}
      <ErrorText error={save.error} />
    </fieldset>
  );
}

function ConnectCalendar({ app, outlook }: { app: CardProps["app"]; outlook: boolean }) {
  return (
    <Choices
      options={[
        { key: "icloud", label: "iCloud", body: <ConnectICloud /> },
        {
          key: "google",
          label: "Google",
          body: <ConnectGoogle connected={false} app={app("google")} />,
        },
        ...(outlook
          ? []
          : [
              {
                key: "outlook",
                label: "Outlook",
                body: <ConnectMicrosoft connected={false} app={app("microsoft")} />,
              },
            ]),
        { key: "link", label: "Calendar link", body: <AddCalendarLink /> },
      ]}
    />
  );
}

function Upcoming() {
  const events = useQuery({ queryKey: ["calendar"], queryFn: () => jarvis.calendarText(7) });
  return (
    <div className="mt-5 border-t border-slate-100 pt-4">
      <h3 className="mb-2 text-sm font-medium text-slate-800">Next 7 days</h3>
      {events.isPending ? (
        <Spinner />
      ) : (
        <pre className="whitespace-pre-wrap font-sans text-sm text-slate-700">
          {events.data?.text}
        </pre>
      )}
      <ErrorText error={events.error} />
    </div>
  );
}

function CalendarCard({ family, connections, canConnect, app }: CardProps) {
  const [another, setAnother] = useState(false);
  const calendar = connections.find((c) => c.id === family.calendar?.id);
  const hasOutlook = connections.some((c) => c.kind === "microsoft");
  // A calendar of its own (not Outlook's): only one per family.
  const ownCalendar = connections.find((c) => ["caldav", "google", "ical"].includes(c.kind));
  return (
    <Card title="Calendar">
      <p className="mb-4 text-sm text-slate-600">
        The family calendar. Everyone can ask Jarvis about it; parents can also add and change
        events (Jarvis always asks first).
      </p>
      {calendar ? (
        <>
          <CalendarAccountChoice family={family} />
          {ownCalendar ? (
            <ConnectionRow connection={ownCalendar} />
          ) : (
            <p className="text-sm text-slate-700">
              Using the Outlook account's calendar (connected under Email).
            </p>
          )}
          {canConnect && !ownCalendar && (
            <div className="mt-4">
              {another ? (
                <ConnectCalendar app={app} outlook={hasOutlook} />
              ) : (
                <button
                  className="text-sm text-slate-600 underline"
                  onClick={() => setAnother(true)}
                >
                  Use another calendar instead (iCloud, Google…)
                </button>
              )}
            </div>
          )}
          <FamilyCalendars family={family} />
          {family.can_manage && <DefaultCalendar />}
          <Upcoming />
        </>
      ) : canConnect ? (
        <ConnectCalendar app={app} outlook={hasOutlook} />
      ) : (
        <p className="text-sm text-slate-500">No family calendar is connected yet.</p>
      )}
    </Card>
  );
}

export default function IntegrationsPage() {
  const { membership } = useAuth();
  const [params] = useSearchParams();
  const permissions = new Set(membership?.permissions ?? []);
  const isChild = Boolean(membership?.is_child);
  const connections = useQuery({ queryKey: ["integrations"], queryFn: jarvis.listConnections });
  const family = useQuery({ queryKey: ["integrations", "family"], queryFn: jarvis.familyAccounts });
  const available = useQuery({
    queryKey: ["integrations", "available"],
    queryFn: jarvis.integrationAvailability,
  });
  const result =
    MICROSOFT_RESULT[params.get("microsoft") ?? ""] ?? GOOGLE_RESULT[params.get("google") ?? ""];
  const apps = useQuery({ queryKey: ["integrations", "apps"], queryFn: jarvis.signInApps });
  const app = (provider: SignInApp["provider"]) => apps.data?.find((a) => a.provider === provider);
  const all = connections.data ?? [];
  const canConnect =
    !isChild && permissions.has("admin.integrations") && Boolean(available.data?.encryption);
  // Anything left over that isn't the family's email or calendar (e.g. from before there
  // was one of each): shown so it can be removed.
  const used = new Set(
    [family.data?.email?.id, ...(family.data?.calendar_options ?? []).map((o) => o.id)].filter(
      Boolean,
    ),
  );
  const extra = all.filter((c) => !used.has(c.id));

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

      {connections.isPending || family.isPending ? (
        <Spinner />
      ) : family.data ? (
        <div className="grid gap-6 md:grid-cols-2">
          <EmailCard family={family.data} connections={all} canConnect={canConnect} app={app} />
          <CalendarCard family={family.data} connections={all} canConnect={canConnect} app={app} />
        </div>
      ) : null}
      <ErrorText error={connections.error ?? family.error} />

      {extra.length > 0 && (
        <Card title="Other connections">
          <p className="mb-3 text-sm text-slate-600">
            Jarvis doesn't use these: a family has one email account and one calendar.
          </p>
          <div className="space-y-3">
            {extra.map((c) => (
              <ConnectionRow key={c.id} connection={c} />
            ))}
          </div>
        </Card>
      )}

      {!isChild && <WhatsAppSetupCard />}
      {available.data?.encryption && <McpServersCard />}
    </div>
  );
}
