import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import { Button, Card, ErrorText, Field, Spinner } from "./ui";

/** The family's file share: a network folder Jarvis keeps in step with a vault. */
export default function FileShareCard() {
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["files", "share"], queryFn: jarvis.fileShare });
  const [path, setPath] = useState("");
  const [confirming, setConfirming] = useState(false);
  const refresh = (data?: unknown) => {
    if (data) queryClient.setQueryData(["files", "share"], data);
    void queryClient.invalidateQueries({ queryKey: ["vaults"] });
  };
  const save = useMutation({
    mutationFn: () => jarvis.setFileShare(path.trim()),
    onSuccess: (data) => {
      setPath("");
      refresh(data);
    },
  });
  const sync = useMutation({ mutationFn: jarvis.syncFileShare, onSuccess: refresh });
  const remove = useMutation({
    mutationFn: jarvis.removeFileShare,
    onSuccess: () => {
      setConfirming(false);
      void queryClient.invalidateQueries({ queryKey: ["files", "share"] });
      void queryClient.invalidateQueries({ queryKey: ["vaults"] });
    },
  });
  const share = status.data?.share;
  const canManage = Boolean(status.data?.can_manage);

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (path.trim()) save.mutate();
  }

  return (
    <Card title="File share">
      <p className="mb-4 text-sm text-slate-600">
        A folder on your network (with subfolders) that Jarvis keeps in step with the{" "}
        <b>File share</b> vault in Knowledge. Add, change or delete files there and Jarvis follows
        within 15 minutes. It reads PDF, Word, Excel, text and Markdown files, and everyone in the
        family can search them.
      </p>
      {status.isPending ? (
        <Spinner />
      ) : share ? (
        <div className="space-y-2 text-sm" data-testid="file-share">
          <p className="font-mono">{share.path}</p>
          <p className="text-slate-600">
            {share.file_count} file{share.file_count === 1 ? "" : "s"}
            {share.skipped_count > 0 && ` · ${share.skipped_count} skipped (type or size)`}
            {" · "}
            {share.last_synced_at
              ? `last checked ${new Date(share.last_synced_at).toLocaleString()}`
              : "first check in progress…"}
          </p>
          {share.last_error && <p className="text-amber-700">{share.last_error}</p>}
          <div className="flex flex-wrap gap-2 pt-1">
            <Button variant="secondary" disabled={sync.isPending} onClick={() => sync.mutate()}>
              {sync.isPending ? "Starting…" : "Check now"}
            </Button>
            {canManage &&
              (confirming ? (
                <>
                  <Button disabled={remove.isPending} onClick={() => remove.mutate()}>
                    Remove (files stay on the share)
                  </Button>
                  <Button variant="secondary" onClick={() => setConfirming(false)}>
                    Keep
                  </Button>
                </>
              ) : (
                <Button variant="secondary" onClick={() => setConfirming(true)}>
                  Remove
                </Button>
              ))}
          </div>
        </div>
      ) : (
        <p className="text-sm text-slate-500">No file share is connected.</p>
      )}
      {canManage && (
        <form className="mt-4 flex items-end gap-2" onSubmit={onSubmit}>
          <div className="flex-1">
            <Field
              id="file-share-path"
              label={share ? "Change folder" : "Network folder"}
              placeholder="\synology\Private Share\Jarvis"
              value={path}
              onChange={(e) => setPath(e.target.value)}
            />
          </div>
          <Button type="submit" disabled={save.isPending || !path.trim()}>
            {save.isPending ? "Checking…" : share ? "Change" : "Connect"}
          </Button>
        </form>
      )}
      <ErrorText error={status.error ?? save.error ?? sync.error ?? remove.error} />
    </Card>
  );
}
