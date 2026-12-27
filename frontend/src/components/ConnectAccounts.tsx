import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { SignInApp } from "../types/api";
import { SignInAppSetup } from "./SignInApp";
import { Button, ErrorText, Field } from "./ui";

function useRefresh() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: ["integrations"] });
    void queryClient.invalidateQueries({ queryKey: ["calendar"] });
  };
}

/** The family's iCloud (or other CalDAV) calendar: Jarvis can read and change it. */
export function ConnectICloud() {
  const refresh = useRefresh();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [other, setOther] = useState(false);
  const [url, setUrl] = useState("");
  const connect = useMutation({
    mutationFn: () =>
      jarvis.addCalDav({
        username: username.trim(),
        password,
        ...(other && url.trim() ? { url: url.trim(), name: new URL(url.trim()).hostname } : {}),
      }),
    onSuccess: () => {
      setPassword("");
      refresh();
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    connect.mutate();
  }

  return (
    <div>
      <p className="mb-4 text-sm text-slate-600">
        Jarvis can read the family's iCloud calendars and (for parents, always after asking) add,
        change and delete events. Use an <b>app-specific password</b>, not the Apple ID password: at{" "}
        <span className="font-mono">account.apple.com</span>, go to Sign-In and Security →
        App-Specific Passwords.
      </p>
      <form className="space-y-3" onSubmit={onSubmit}>
        <Field
          id="caldav-user"
          label="Apple ID (email)"
          autoComplete="username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          required
        />
        <Field
          id="caldav-password"
          label="App-specific password"
          type="password"
          autoComplete="off"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
        <label className="flex items-center gap-2 text-xs text-slate-500">
          <input type="checkbox" checked={other} onChange={(e) => setOther(e.target.checked)} />
          Another CalDAV server (Fastmail, Nextcloud…)
        </label>
        {other && (
          <Field
            id="caldav-url"
            label="CalDAV address (https://…)"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            required
          />
        )}
        <ErrorText error={connect.error} />
        <Button type="submit" disabled={connect.isPending || !username.trim() || !password}>
          {connect.isPending ? "Checking…" : "Connect calendar"}
        </Button>
      </form>
    </div>
  );
}

const KNOWN_DOMAINS = [
  "gmail.com",
  "googlemail.com",
  "icloud.com",
  "me.com",
  "mac.com",
  "yahoo.com",
  "yahoo.co.uk",
  "fastmail.com",
];

/** The family's email account by password (Gmail, iCloud, Yahoo…). */
export function ConnectEmail() {
  const refresh = useRefresh();
  const [address, setAddress] = useState("");
  const [password, setPassword] = useState("");
  const [imapHost, setImapHost] = useState("");
  const [smtpHost, setSmtpHost] = useState("");
  const domain = address.split("@")[1]?.toLowerCase() ?? "";
  const needsServers = domain !== "" && !KNOWN_DOMAINS.includes(domain);
  const connect = useMutation({
    mutationFn: () =>
      jarvis.addImap({
        address: address.trim(),
        password,
        ...(needsServers ? { imap_host: imapHost.trim(), smtp_host: smtpHost.trim() } : {}),
      }),
    onSuccess: () => {
      setPassword("");
      refresh();
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    connect.mutate();
  }

  return (
    <div>
      <p className="mb-4 text-sm text-slate-600">
        Use an <b>app password</b>: Gmail at{" "}
        <span className="font-mono">myaccount.google.com/apppasswords</span>, iCloud at{" "}
        <span className="font-mono">account.apple.com</span>.
      </p>
      <form className="space-y-3" onSubmit={onSubmit}>
        <Field
          id="imap-address"
          label="Email address"
          type="email"
          autoComplete="username"
          value={address}
          onChange={(e) => setAddress(e.target.value)}
          required
        />
        <Field
          id="imap-password"
          label="App password"
          type="password"
          autoComplete="off"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
        {needsServers && (
          <>
            <Field
              id="imap-host"
              label="Incoming (IMAP) server"
              placeholder="imap.example.com"
              value={imapHost}
              onChange={(e) => setImapHost(e.target.value)}
              required
            />
            <Field
              id="smtp-host"
              label="Outgoing (SMTP) server"
              placeholder="smtp.example.com"
              value={smtpHost}
              onChange={(e) => setSmtpHost(e.target.value)}
              required
            />
          </>
        )}
        <ErrorText error={connect.error} />
        <Button type="submit" disabled={connect.isPending || !address.trim() || !password}>
          {connect.isPending ? "Checking…" : "Connect email"}
        </Button>
      </form>
    </div>
  );
}

export function ConnectGoogle({
  connected,
  app,
}: {
  connected: boolean;
  app: SignInApp | undefined;
}) {
  const start = useMutation({
    mutationFn: jarvis.startGoogle,
    onSuccess: ({ authorize_url }) => window.location.assign(authorize_url),
  });
  return (
    <div>
      <p className="mb-4 text-sm text-slate-600">
        Jarvis can read the family's Google calendars and (for parents, always after asking) add,
        change and delete events.
      </p>
      {app && <SignInAppSetup app={app} />}
      {app?.ready && (
        <>
          <ErrorText error={start.error} />
          <Button onClick={() => start.mutate()} disabled={start.isPending}>
            {connected ? "Reconnect Google" : "Connect Google"}
          </Button>
        </>
      )}
    </div>
  );
}

/** The family's Outlook account: its mail and its calendar. */
export function ConnectMicrosoft({
  connected,
  app,
}: {
  connected: boolean;
  app: SignInApp | undefined;
}) {
  const start = useMutation({
    mutationFn: jarvis.startMicrosoft,
    onSuccess: ({ authorize_url }) => window.location.assign(authorize_url),
  });
  return (
    <div>
      <p className="mb-4 text-sm text-slate-600">
        For Outlook.com, Hotmail and Microsoft 365 accounts. Sign in with the family's mailbox (not
        your own). Its calendar can be the family calendar too.
      </p>
      {app && <SignInAppSetup app={app} />}
      {app?.ready && (
        <>
          <ErrorText error={start.error} />
          <Button onClick={() => start.mutate()} disabled={start.isPending}>
            {connected ? "Reconnect Outlook" : "Connect Outlook"}
          </Button>
        </>
      )}
    </div>
  );
}

/** A read-only calendar link (webcal://). */
export function AddCalendarLink() {
  const refresh = useRefresh();
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const add = useMutation({
    mutationFn: () => jarvis.addCalendarLink(name.trim(), url.trim()),
    onSuccess: () => {
      setName("");
      setUrl("");
      refresh();
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    add.mutate();
  }

  return (
    <div>
      <p className="mb-4 text-sm text-slate-600">
        Read-only: Jarvis can see the events but not add any. If you use iCloud, connect it as an
        iCloud calendar instead, so Jarvis can add events too. Paste a <code>webcal://</code> link
        (Google and Outlook have similar “secret address in iCal format” links).
      </p>
      <form className="space-y-3" onSubmit={onSubmit}>
        <Field
          id="calendar-name"
          label="Name"
          placeholder="e.g. Family"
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
        <ErrorText error={add.error} />
        <Button type="submit" disabled={add.isPending || !name.trim() || !url.trim()}>
          Add calendar
        </Button>
      </form>
    </div>
  );
}
