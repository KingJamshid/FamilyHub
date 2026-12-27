import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import { Button, Card, ErrorText, Field } from "./ui";

const day = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString() : "never");

/** Personal access tokens: use Jarvis's tools from another AI app (Claude Desktop, an IDE). */
export default function AccessTokensCard() {
  const { can, membership } = useAuth();
  const queryClient = useQueryClient();
  const tokens = useQuery({ queryKey: ["access-tokens"], queryFn: jarvis.listAccessTokens });
  const [name, setName] = useState("");
  const [created, setCreated] = useState<string | null>(null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["access-tokens"] });
  const create = useMutation({
    mutationFn: () => jarvis.createAccessToken(name.trim(), 90),
    onSuccess: (data) => {
      setName("");
      setCreated(data.token);
      void refresh();
    },
  });
  const revoke = useMutation({ mutationFn: jarvis.revokeAccessToken, onSuccess: refresh });

  if (membership?.is_child || !can("mcp.use")) return null;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) create.mutate();
  };
  const endpoint = `${window.location.origin}/mcp`;

  return (
    <Card title="Use Jarvis from other AI apps">
      <p className="mb-3 text-sm text-slate-600">
        Apps that support MCP can use Jarvis's tools (calendars, reminders, email search) as you.
        They can't do anything that needs your confirmation, like sending email. Server address:{" "}
        <code className="rounded bg-slate-100 px-1">{endpoint}</code>
      </p>
      {created && (
        <div className="mb-3 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm">
          <p className="font-medium">Copy this token now. It won't be shown again.</p>
          <code className="mt-1 block break-all" data-testid="new-token">
            {created}
          </code>
          <Button
            variant="secondary"
            className="mt-2"
            onClick={() => void navigator.clipboard.writeText(created).then(() => setCreated(null))}
          >
            Copy and hide
          </Button>
        </div>
      )}
      <ul className="mb-3 divide-y divide-slate-100 text-sm">
        {(tokens.data ?? []).map((t) => (
          <li key={t.id} className="flex items-center justify-between gap-2 py-2">
            <span>
              <span className="font-medium">{t.name}</span>{" "}
              <span className="text-xs text-slate-500">
                …{t.hint} · last used {day(t.last_used_at)} · expires {day(t.expires_at)}
              </span>
            </span>
            <Button
              variant="secondary"
              disabled={revoke.isPending}
              onClick={() => revoke.mutate(t.id)}
            >
              Revoke
            </Button>
          </li>
        ))}
      </ul>
      <form className="flex items-end gap-2" onSubmit={submit}>
        <div className="flex-1">
          <Field
            id="token-name"
            label="New token for"
            placeholder="e.g. Claude Desktop on my laptop"
            maxLength={80}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </div>
        <Button type="submit" disabled={!name.trim() || create.isPending}>
          Create
        </Button>
      </form>
      <ErrorText error={tokens.error ?? create.error ?? revoke.error} />
    </Card>
  );
}
