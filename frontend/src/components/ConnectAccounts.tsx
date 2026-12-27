import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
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
