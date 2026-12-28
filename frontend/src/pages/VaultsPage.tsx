import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button, Card, ErrorText, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { StoredObject, Vault } from "../types/api";

function vaultLabel(v: Vault): string {
  if (v.is_mine) return "My vault";
  if (v.vault_type === "tenant") return `${v.name} vault`;
  if (v.owner_name) return `${v.owner_name}'s vault`;
  return v.name;
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

async function saveFile(obj: StoredObject) {
  const blob = await jarvis.downloadObject(obj.id);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = obj.filename;
  link.click();
  URL.revokeObjectURL(url);
}

function VaultContents({ vault }: { vault: Vault }) {
  const queryClient = useQueryClient();
  const key = ["vault-objects", vault.id];
  const objects = useQuery({ queryKey: key, queryFn: () => jarvis.listObjects(vault.id) });
  const upload = useMutation({
    mutationFn: (file: File) => jarvis.uploadObject(vault.id, file),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: key }),
  });
  const remove = useMutation({
    mutationFn: jarvis.deleteObject,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: key }),
  });
  const [downloadError, setDownloadError] = useState<unknown>(null);

  return (
    <Card title={vaultLabel(vault)}>
      <div className="space-y-4">
        {vault.can_write ? (
          <label className="inline-block cursor-pointer rounded-lg border border-dashed border-slate-300 px-4 py-3 text-sm text-slate-600 hover:bg-slate-50">
            {upload.isPending ? "Uploading…" : "Upload a file"}
            <input
              type="file"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) upload.mutate(file);
                e.target.value = "";
              }}
            />
          </label>
        ) : (
          <p className="text-sm text-slate-500">
            {vault.vault_type === "folder"
              ? "These files come from your file share (Settings → Connections). Add, change or delete them there."
              : "You can view this vault but not add to it."}
          </p>
        )}
        <ErrorText error={upload.error ?? remove.error ?? downloadError} />
        {objects.isPending && <Spinner />}
        {objects.data?.length === 0 && <p className="text-sm text-slate-500">No files yet.</p>}
        <ul className="divide-y divide-slate-100 text-sm">
          {objects.data?.map((o) => (
            <li key={o.id} className="flex items-center justify-between py-2">
              <button
                className="text-left text-indigo-700 hover:underline"
                onClick={() => {
                  setDownloadError(null);
                  saveFile(o).catch(setDownloadError);
                }}
              >
                {o.filename}
              </button>
              <span className="flex items-center gap-3 text-slate-400">
                {formatSize(o.size_bytes)}
                {vault.can_write && (
                  <Button variant="secondary" onClick={() => remove.mutate(o.id)}>
                    Delete
                  </Button>
                )}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </Card>
  );
}

/** Knowledge > Vaults: the family's files. */
export default function VaultsSection() {
  const { activeMembership } = useAuth();
  const vaults = useQuery({
    queryKey: ["vaults", activeMembership?.tenant_id],
    queryFn: jarvis.listVaults,
  });
  const [selected, setSelected] = useState<string | null>(null);
  const current = vaults.data?.find((v) => v.id === selected) ?? vaults.data?.[0];

  return (
    <div className="grid gap-6 md:grid-cols-[220px_1fr]">
      <nav aria-label="Vaults" className="space-y-1">
        {vaults.isPending && <Spinner />}
        {vaults.data?.map((v) => (
          <button
            key={v.id}
            className={`block w-full rounded-md px-3 py-1.5 text-left text-sm ${
              current?.id === v.id
                ? "bg-indigo-50 font-medium text-indigo-700"
                : "hover:bg-slate-100"
            }`}
            onClick={() => setSelected(v.id)}
          >
            {vaultLabel(v)}
          </button>
        ))}
      </nav>
      {current && <VaultContents key={current.id} vault={current} />}
    </div>
  );
}
