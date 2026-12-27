import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { SignInApp } from "../types/api";
import { SignInAppSetup } from "./SignInApp";
import { Button, Card, ErrorText, Field } from "./ui";

export function ConnectICloud() {
  const queryClient = useQueryClient();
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
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      void queryClient.invalidateQueries({ queryKey: ["calendar"] });
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    connect.mutate();
  }

  return (
    <Card title="iPhone calendar (with changes)">
      <p className="mb-4 text-sm text-slate-600">
        Lets Jarvis add, change and delete events in your iCloud calendar. Use an{" "}
        <b>app-specific password</b>, not your Apple ID password: at{" "}
        <span className="font-mono">account.apple.com</span>, go to Sign-In and Security →
        App-Specific Passwords. Only you can use this account.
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
    </Card>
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

export function ConnectEmail() {
  const queryClient = useQueryClient();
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
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    connect.mutate();
  }

  return (
    <Card title="Other email (Gmail, iCloud, Yahoo…)">
      <p className="mb-4 text-sm text-slate-600">
        Use an <b>app password</b>: Gmail at{" "}
        <span className="font-mono">myaccount.google.com/apppasswords</span>, iCloud at{" "}
        <span className="font-mono">account.apple.com</span>. Jarvis can search, read and draft
        emails, and always asks before sending. For Outlook.com or Hotmail, use{" "}
        <b>Connect Microsoft</b> instead.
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
    </Card>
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
    <Card title="Google Calendar">
      <p className="mb-4 text-sm text-slate-600">
        Lets Jarvis see and add to your Google calendars. It always asks before adding, changing or
        deleting an event. Only you can use your account.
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
    </Card>
  );
}
