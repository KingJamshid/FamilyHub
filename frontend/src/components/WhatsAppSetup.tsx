import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import QRCode from "qrcode";
import { type FormEvent, useEffect, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { WhatsAppSetup } from "../types/api";
import { Button, Card, ErrorText, Field } from "./ui";

const STATE_LABEL: Record<string, string> = {
  not_set_up: "Not set up",
  stopped: "Off",
  starting: "Starting…",
  waiting_for_scan: "Waiting for the Jarvis phone to scan the code",
  connected: "Connected",
  reconnecting: "Reconnecting…",
  logged_out: "Logged out by WhatsApp",
  error: "Couldn't start",
};
// While the bridge is changing state, check again every couple of seconds.
const BUSY = new Set(["starting", "waiting_for_scan", "reconnecting"]);

function QrImage({ text }: { text: string }) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void QRCode.toDataURL(text, { margin: 1, width: 240 }).then((url) => {
      if (live) setSrc(url);
    });
    return () => {
      live = false;
    };
  }, [text]);
  return src ? (
    <img
      src={src}
      alt="QR code to link the Jarvis phone"
      className="h-60 w-60"
      data-testid="whatsapp-qr"
    />
  ) : null;
}

/** The family's own Jarvis WhatsApp number: set up, link the phone, see its status. */
export default function WhatsAppSetupCard() {
  const queryClient = useQueryClient();
  const setup = useQuery({
    queryKey: ["whatsapp", "setup"],
    queryFn: jarvis.whatsappSetup,
    refetchInterval: (query) => (BUSY.has(query.state.data?.state ?? "") ? 2000 : false),
  });
  const [number, setNumber] = useState("");
  const done = (data: WhatsAppSetup) => {
    queryClient.setQueryData(["whatsapp", "setup"], data);
    void queryClient.invalidateQueries({ queryKey: ["messaging-config"] });
  };
  const save = useMutation({
    mutationFn: (enabled: boolean) =>
      jarvis.saveWhatsappSetup(number.trim() || (setup.data?.number ?? ""), enabled),
    onSuccess: (data) => {
      setNumber("");
      done(data);
    },
  });
  const relink = useMutation({ mutationFn: jarvis.relinkWhatsapp, onSuccess: done });
  const remove = useMutation({
    mutationFn: jarvis.removeWhatsappSetup,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["whatsapp"] }),
  });
  const data = setup.data;
  if (!data) return <ErrorText error={setup.error} />;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate(true);
  };
  const busy = save.isPending || relink.isPending || remove.isPending;

  return (
    <Card title="WhatsApp for Jarvis">
      <p className="mb-3 text-sm text-slate-600">
        Jarvis's own WhatsApp number for this family: everyone links their phone to it in Settings
        and messages Jarvis there. Use a spare SIM or phone just for Jarvis, never your own number:
        running WhatsApp this way is against WhatsApp's terms, and the number could be banned.
      </p>
      {data.number && (
        <p className="mb-2 text-sm">
          <span className="font-medium">{data.number}</span>
          {" · "}
          <span data-testid="whatsapp-state">{STATE_LABEL[data.state] ?? data.state}</span>
        </p>
      )}
      {data.error && <p className="mb-2 text-sm text-amber-800">{data.error}</p>}
      {data.qr && (
        <div className="mb-3 space-y-2">
          <QrImage text={data.qr} />
          <p className="text-xs text-slate-600">
            On the Jarvis phone, open WhatsApp &gt; Settings &gt; Linked devices &gt; Link a device,
            and scan this code. It refreshes every so often; this page keeps up.
          </p>
        </div>
      )}
      {data.can_change ? (
        <>
          {(!data.number || data.state === "not_set_up") && (
            <form className="flex items-end gap-2" onSubmit={submit}>
              <div className="flex-1">
                <Field
                  id="whatsapp-number"
                  label="Jarvis's WhatsApp number"
                  placeholder="+44 7700 900123"
                  value={number}
                  onChange={(e) => setNumber(e.target.value)}
                />
              </div>
              <Button type="submit" disabled={number.trim().length < 8 || busy}>
                Set up
              </Button>
            </form>
          )}
          {data.number && data.state !== "not_set_up" && (
            <div className="flex flex-wrap gap-2">
              {data.enabled ? (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => save.mutate(false)}
                >
                  Turn off
                </Button>
              ) : (
                <Button type="button" disabled={busy} onClick={() => save.mutate(true)}>
                  Turn on
                </Button>
              )}
              {data.enabled && (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => relink.mutate()}
                >
                  Link the phone again
                </Button>
              )}
              <Button
                type="button"
                variant="secondary"
                disabled={busy}
                onClick={() => remove.mutate()}
              >
                Remove
              </Button>
            </div>
          )}
        </>
      ) : (
        !data.number && (
          <p className="text-sm text-slate-600">
            The owner or an admin can set up Jarvis's number here.
          </p>
        )
      )}
      <ErrorText error={save.error ?? relink.error ?? remove.error} />
    </Card>
  );
}
