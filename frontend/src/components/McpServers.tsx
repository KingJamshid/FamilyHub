import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { McpServerItem } from "../types/api";
import { Button, Card, ErrorText, Field } from "./ui";

function ServerCard({ server, canManage }: { server: McpServerItem; canManage: boolean }) {
  const queryClient = useQueryClient();
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["mcp"] });
  const setTool = useMutation({
    mutationFn: (v: { toolId: string; enabled: boolean; readOnly: boolean }) =>
      jarvis.setMcpTool(server.id, v.toolId, v.enabled, v.readOnly),
    onSuccess: refresh,
  });
  const reload = useMutation({
    mutationFn: () => jarvis.refreshMcpServer(server.id),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: () => jarvis.removeMcpServer(server.id),
    onSuccess: refresh,
  });

  return (
    <li className="py-3" data-testid="mcp-server">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-sm font-medium">{server.name}</p>
          <p className="text-xs text-slate-500">
            {server.kind === "platform" ? "Provided by this Jarvis" : server.url}
            {server.status === "error" && (
              <span className="ml-1 text-amber-700">· {server.last_error}</span>
            )}
          </p>
        </div>
        {canManage && (
          <div className="flex shrink-0 gap-3 text-sm">
            <button className="text-indigo-600 hover:underline" onClick={() => reload.mutate()}>
              Refresh
            </button>
            <button className="text-red-600 hover:underline" onClick={() => remove.mutate()}>
              Remove
            </button>
          </div>
        )}
      </div>
      <ul className="mt-2 space-y-1">
        {server.tools.map((t) => (
          <li key={t.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={t.enabled}
                disabled={!canManage || t.missing}
                onChange={(e) =>
                  setTool.mutate({ toolId: t.id, enabled: e.target.checked, readOnly: t.read_only })
                }
                aria-label={`Use ${t.name}`}
              />
              <span className={t.missing ? "text-slate-400 line-through" : ""}>{t.name}</span>
            </label>
            <label className="flex items-center gap-1 text-xs text-slate-500">
              <input
                type="checkbox"
                checked={t.read_only}
                disabled={!canManage || t.missing}
                onChange={(e) =>
                  setTool.mutate({ toolId: t.id, enabled: t.enabled, readOnly: e.target.checked })
                }
                aria-label={`${t.name} is read-only`}
              />
              read-only (runs without asking)
            </label>
            <span className="basis-full pl-6 text-xs text-slate-500">{t.description}</span>
          </li>
        ))}
      </ul>
      <ErrorText error={setTool.error ?? reload.error ?? remove.error} />
    </li>
  );
}

export default function McpServersCard() {
  const { can, membership } = useAuth();
  const queryClient = useQueryClient();
  const canManage = can("admin.integrations") && !membership?.is_child;
  const servers = useQuery({ queryKey: ["mcp", "servers"], queryFn: jarvis.listMcpServers });
  const platform = useQuery({
    queryKey: ["mcp", "platform"],
    queryFn: jarvis.listMcpPlatform,
    enabled: canManage,
  });
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["mcp"] });
  const addRemote = useMutation({
    mutationFn: () =>
      jarvis.addMcpRemote({ name: name.trim(), url: url.trim(), token: token || undefined }),
    onSuccess: () => {
      setName("");
      setUrl("");
      setToken("");
      void refresh();
    },
  });
  const addPlatform = useMutation({ mutationFn: jarvis.addMcpPlatform, onSuccess: refresh });

  if (membership?.is_child) return null;
  const list = servers.data ?? [];
  const added = new Set(list.map((s) => s.name));
  const offered = (platform.data ?? []).filter((p) => !added.has(p.name));

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    addRemote.mutate();
  }

  return (
    <Card title="Extra tools (MCP)">
      <p className="mb-3 text-sm text-slate-600">
        MCP servers give Jarvis more tools. Each tool starts switched off. When it's on, Jarvis asks
        before using it unless you mark it read-only. Children can't use these tools.
      </p>
      {list.length === 0 ? (
        <p className="text-sm text-slate-500">No MCP servers yet.</p>
      ) : (
        <ul className="divide-y divide-slate-100">
          {list.map((s) => (
            <ServerCard key={s.id} server={s} canManage={canManage} />
          ))}
        </ul>
      )}
      {canManage && offered.length > 0 && (
        <div className="mt-4 flex flex-wrap gap-2">
          {offered.map((p) => (
            <Button key={p.key} variant="secondary" onClick={() => addPlatform.mutate(p.key)}>
              Add {p.name}
            </Button>
          ))}
        </div>
      )}
      {canManage && (
        <form className="mt-4 space-y-2" onSubmit={onSubmit}>
          <p className="text-sm font-medium">Add a remote MCP server</p>
          <Field
            id="mcp-name"
            label="Server name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
          />
          <Field
            id="mcp-url"
            label="Address (https://…)"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            required
          />
          <Field
            id="mcp-token"
            label="Access token (optional)"
            type="password"
            autoComplete="off"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
          <Button type="submit" disabled={addRemote.isPending || !name.trim() || !url.trim()}>
            Add server
          </Button>
        </form>
      )}
      <ErrorText error={addRemote.error ?? addPlatform.error ?? servers.error} />
    </Card>
  );
}
