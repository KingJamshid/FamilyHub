import { useMutation } from "@tanstack/react-query";
import QRCode from "qrcode";
import { useEffect, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { PairingCode } from "../types/api";
import { Button, ErrorText } from "./ui";

function useCountdown(expiresAt: string | undefined): string | null {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!expiresAt) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [expiresAt]);
  if (!expiresAt) return null;
  const remaining = Math.max(0, Math.floor((new Date(expiresAt).getTime() - now) / 1000));
  if (remaining === 0) return "expired";
  return `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, "0")}`;
}

/** Shows a one-time code and QR that sign a child's device in to their account. */
export default function PairingPanel({
  childId,
  childName,
}: {
  childId: string;
  childName: string;
}) {
  const [code, setCode] = useState<PairingCode | null>(null);
  const [qr, setQr] = useState<string | null>(null);
  const issue = useMutation({
    mutationFn: () => jarvis.issuePairingCode(childId),
    onSuccess: async (next) => {
      setCode(next);
      setQr(await QRCode.toDataURL(next.pair_url, { margin: 1, width: 180 }));
    },
  });
  const countdown = useCountdown(code?.expires_at);

  if (!code || countdown === "expired") {
    return (
      <div className="space-y-2">
        {countdown === "expired" && <p className="text-sm text-slate-500">That code expired.</p>}
        <Button variant="secondary" disabled={issue.isPending} onClick={() => issue.mutate()}>
          Set up {childName}'s device
        </Button>
        <ErrorText error={issue.error} />
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-4 rounded-lg bg-indigo-50 p-4">
      {qr && <img src={qr} alt={`QR code to set up ${childName}'s device`} className="rounded" />}
      <div className="space-y-1">
        <p className="text-sm text-slate-600">
          On {childName}'s device, open Jarvis and choose <b>“I'm joining my family”</b>, then
          enter:
        </p>
        <p className="font-mono text-3xl tracking-widest" data-testid="pairing-code">
          {code.code}
        </p>
        <p className="text-xs text-slate-500">Works once · expires in {countdown}</p>
      </div>
    </div>
  );
}
