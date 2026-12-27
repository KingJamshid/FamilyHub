import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { SignInApp } from "../types/api";
import { Button, ErrorText, Field } from "./ui";

const GUIDE: Record<SignInApp["provider"], { name: string; where: string; steps: string[] }> = {
  microsoft: {
    name: "Microsoft",
    where: "https://entra.microsoft.com",
    steps: [
      "Sign in at entra.microsoft.com (any Microsoft account) and open App registrations > New registration.",
      "Name it “Jarvis (home)”. Account types: “Accounts in any organizational directory and personal Microsoft accounts”.",
      "Redirect URI: platform Web, and paste the address below.",
      "Copy the Application (client) ID. Under Certificates & secrets, add a client secret and copy its Value.",
      "Under API permissions > Microsoft Graph > Delegated, add offline_access, openid, email, User.Read, Mail.ReadWrite, Mail.Send and Calendars.ReadWrite.",
    ],
  },
  google: {
    name: "Google",
    where: "https://console.cloud.google.com",
    steps: [
      "In console.cloud.google.com, create a project and enable the Google Calendar API.",
      "Set up the OAuth consent screen (External), adding yourselves as test users.",
      "Create credentials: OAuth client ID, type Web application, and add the address below as an authorised redirect URI.",
      "Copy the client ID and client secret.",
    ],
  },
};

/** Where an owner or admin enters the family's own app registration for sign-in. */
export function SignInAppSetup({ app }: { app: SignInApp }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(!app.ready);
  const [clientId, setClientId] = useState(app.client_id ?? "");
  const [secret, setSecret] = useState("");
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["integrations"] });
  const save = useMutation({
    mutationFn: () =>
      jarvis.setSignInApp(app.provider, clientId.trim(), secret.trim() || undefined),
    onSuccess: () => {
      setSecret("");
      setOpen(false);
      void refresh();
    },
  });
  const remove = useMutation({
    mutationFn: () => jarvis.removeSignInApp(app.provider),
    onSuccess: () => void refresh(),
  });
  const guide = GUIDE[app.provider];
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };

  if (!app.can_change) {
    return app.ready ? null : (
      <p className="mb-3 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">
        {guide.name} sign-in isn't set up for this family yet. Ask the owner or an admin to set it
        up on this page.
      </p>
    );
  }
  if (!open) {
    return (
      <p className="mb-3 text-xs text-slate-500">
        {app.source === "family"
          ? `Using the family's own ${guide.name} app (${app.client_id}).`
          : `Using this server's ${guide.name} app.`}{" "}
        <button type="button" className="text-indigo-600 underline" onClick={() => setOpen(true)}>
          {app.source === "family" ? "Change" : "Use the family's own"}
        </button>
        {app.source === "family" && (
          <>
            {" · "}
            <button
              type="button"
              className="text-indigo-600 underline"
              disabled={remove.isPending}
              onClick={() => remove.mutate()}
            >
              Remove
            </button>
          </>
        )}
      </p>
    );
  }
  return (
    <form className="mb-4 space-y-3 rounded-lg border border-slate-200 p-3" onSubmit={submit}>
      <p className="text-sm font-medium text-slate-700">Set up {guide.name} sign-in (once)</p>
      <ol className="list-decimal space-y-1 pl-5 text-xs text-slate-600">
        {guide.steps.map((step) => (
          <li key={step}>{step}</li>
        ))}
      </ol>
      <div className="space-y-1">
        <span className="block text-sm font-medium text-slate-700">Redirect address</span>
        <code
          className="block break-all rounded bg-slate-100 px-2 py-1 text-xs"
          data-testid="redirect-uri"
        >
          {app.redirect_uri}
        </code>
      </div>
      <Field
        id={`${app.provider}-client-id`}
        label="Client ID"
        value={clientId}
        onChange={(e) => setClientId(e.target.value)}
        autoComplete="off"
      />
      <Field
        id={`${app.provider}-client-secret`}
        label={app.source === "family" ? "Client secret (leave blank to keep it)" : "Client secret"}
        type="password"
        value={secret}
        onChange={(e) => setSecret(e.target.value)}
        autoComplete="off"
      />
      <p className="text-xs text-slate-500">
        Stored encrypted for this family and never shown again. Secrets expire (Microsoft: at most
        24 months), so note the date.
      </p>
      <div className="flex gap-2">
        <Button type="submit" disabled={clientId.trim().length < 8 || save.isPending}>
          Save
        </Button>
        {app.ready && (
          <Button type="button" variant="secondary" onClick={() => setOpen(false)}>
            Cancel
          </Button>
        )}
      </div>
      <ErrorText error={save.error ?? remove.error} />
    </form>
  );
}
