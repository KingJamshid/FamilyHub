import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import * as jarvis from "../services/jarvis";
import { disablePush, enablePush, pushEnabledHere, pushSupported } from "../services/notifications";
import type { ChannelIdentity, LinkStarted, MessagingConfig } from "../types/api";
import { Button, Card, ErrorText, Spinner } from "./ui";

const ATTEMPT_HELP: Record<string, string> = {
  "whatsapp: would be charged (paid messages are off)":
    "WhatsApp: you haven't messaged Jarvis in the last 24 hours, so it would cost money",
  "whatsapp: not linked": "WhatsApp: not linked",
  "whatsapp: not running": "WhatsApp: this family doesn't have a Jarvis number yet",
  "push: not set up": "Notifications: not set up on this Jarvis",
  "push: no devices with notifications on": "Notifications: not turned on on any device",
  "email: not set up": "Email: not set up on this Jarvis",
};

function PendingLink({ link, identity }: { link: LinkStarted | null; identity: ChannelIdentity }) {
  const code = link?.code;
  return (
    <div className="space-y-3 text-sm" data-testid="whatsapp-pending">
      {code ? (
        <>
          <p>
            From your phone, send this message to Jarvis on WhatsApp
            {link.number ? ` (${link.number})` : ""}:
          </p>
          <p className="rounded-lg bg-slate-100 px-3 py-2 text-center font-mono text-lg tracking-widest">
            {link.message}
          </p>
          {link.link_url && (
            <a
              className="inline-block rounded-lg bg-green-600 px-4 py-2 font-medium text-white hover:bg-green-700"
              href={link.link_url}
              target="_blank"
              rel="noreferrer"
            >
              Open WhatsApp
            </a>
          )}
        </>
      ) : (
        <p>A link is waiting for the code from your phone. Start again to get a new code.</p>
      )}
      <p className="text-xs text-slate-500">
        The code works once and expires in 10 minutes
        {identity.link_expires_at
          ? ` (at ${new Date(identity.link_expires_at).toLocaleTimeString()})`
          : ""}
        .
      </p>
    </div>
  );
}

function WhatsAppCard({ config }: { config: MessagingConfig }) {
  const queryClient = useQueryClient();
  const [link, setLink] = useState<LinkStarted | null>(null);
  const channels = useQuery({
    queryKey: ["channels"],
    queryFn: jarvis.listChannels,
    // While waiting for the code from the phone, check for it every few seconds.
    refetchInterval: (query) =>
      query.state.data?.some((c) => c.status === "pending") ? 3000 : false,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["channels"] });
  const start = useMutation({
    mutationFn: jarvis.startWhatsAppLink,
    onSuccess: (started) => {
      setLink(started);
      void refresh();
    },
  });
  const approve = useMutation({ mutationFn: jarvis.approveChannel, onSuccess: refresh });
  const unlink = useMutation({ mutationFn: jarvis.unlinkChannel, onSuccess: refresh });

  if (!config.whatsapp.number) {
    return (
      <Card title="WhatsApp">
        <p className="text-sm text-slate-600">
          This family doesn't have a Jarvis WhatsApp number yet. The owner or an admin can set one
          up in Settings → Connections.
        </p>
      </Card>
    );
  }
  const whatsapp = (channels.data ?? []).filter((c) => c.channel === "whatsapp");
  const active = whatsapp.find((c) => c.status === "active");
  const waiting = whatsapp.find((c) => c.status === "awaiting_approval");
  const pending = whatsapp.find((c) => c.status === "pending");

  return (
    <Card title="WhatsApp">
      {channels.isPending && <Spinner />}
      {active && (
        <div className="flex items-center justify-between text-sm">
          <p>
            Linked: <b data-testid="whatsapp-number">{active.address}</b>. Message Jarvis any time.
          </p>
          <button className="text-red-600 hover:underline" onClick={() => unlink.mutate(active.id)}>
            Unlink
          </button>
        </div>
      )}
      {!active && waiting && (
        <div className="space-y-3 text-sm" data-testid="whatsapp-approve">
          <p>
            <b>{waiting.address}</b> sent your code. Is this your phone number?
          </p>
          <div className="flex gap-2">
            <Button onClick={() => approve.mutate(waiting.id)} disabled={approve.isPending}>
              Yes, link it
            </Button>
            <Button variant="secondary" onClick={() => unlink.mutate(waiting.id)}>
              No, that's not me
            </Button>
          </div>
        </div>
      )}
      {!active && !waiting && pending && <PendingLink link={link} identity={pending} />}
      {!active && !waiting && (
        <div className="mt-3 space-y-2">
          {!pending && (
            <p className="text-sm text-slate-600">
              Chat with Jarvis and get reminders on WhatsApp. Replies are always free.
            </p>
          )}
          <Button variant={pending ? "secondary" : "primary"} onClick={() => start.mutate()}>
            {pending ? "Get a new code" : "Link WhatsApp"}
          </Button>
        </div>
      )}
      <ErrorText error={start.error ?? approve.error ?? unlink.error ?? channels.error} />
    </Card>
  );
}

function NotificationsCard({ config }: { config: MessagingConfig }) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    void pushEnabledHere().then(setEnabled);
  }, []);
  const toggle = useMutation({
    mutationFn: async () => {
      setProblem(null);
      if (enabled) await disablePush();
      else await enablePush(config.push_public_key ?? "");
    },
    onSuccess: () => setEnabled(!enabled),
    onError: (error) => setProblem(error instanceof Error ? error.message : String(error)),
  });
  const test = useMutation({ mutationFn: jarvis.sendTestNotification });
  const result = test.data;

  return (
    <Card title="Reminders and notifications">
      <p className="mb-3 text-sm text-slate-600">
        Jarvis uses the first free way to reach you: WhatsApp (if you messaged it in the last 24
        hours), then notifications on your devices, then email. It never sends anything that costs
        money{config.paid_messages_allowed ? " unless the owner has allowed it" : ""}.
      </p>
      {config.push_public_key && pushSupported() ? (
        <div className="mb-3 flex items-center justify-between text-sm">
          <span>Notifications on this device: {enabled ? "on" : "off"}</span>
          <Button variant="secondary" onClick={() => toggle.mutate()} disabled={toggle.isPending}>
            {enabled ? "Turn off" : "Turn on"}
          </Button>
        </div>
      ) : (
        <p className="mb-3 text-sm text-slate-500">
          {config.push_public_key
            ? "This browser can't show notifications. On iPhone, add Jarvis to your Home Screen first."
            : "Device notifications aren't set up on this Jarvis."}
        </p>
      )}
      {problem && <p className="mb-3 text-sm text-red-600">{problem}</p>}
      <Button onClick={() => test.mutate()} disabled={test.isPending}>
        Send me a test
      </Button>
      {result && (
        <div className="mt-3 text-sm" role="status" data-testid="test-result">
          {result.status === "sent" ? (
            <p className="text-green-700">
              Sent by {result.channel === "push" ? "notification" : result.channel}.
            </p>
          ) : (
            <>
              <p className="text-amber-800">Couldn't reach you for free right now:</p>
              <ul className="ml-5 list-disc text-slate-600">
                {result.attempts.map((a) => (
                  <li key={a}>{ATTEMPT_HELP[a] ?? a}</li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
      <ErrorText error={test.error} />
      <BriefingSetting />
    </Card>
  );
}

function BriefingSetting() {
  const queryClient = useQueryClient();
  const briefing = useQuery({ queryKey: ["briefing"], queryFn: jarvis.getBriefing });
  const save = useMutation({
    mutationFn: jarvis.setBriefing,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["briefing"] }),
  });
  if (!briefing.data) return null;
  const at = briefing.data.at.slice(0, 5);
  return (
    <div className="mt-5 border-t border-slate-100 pt-4 text-sm">
      <label className="flex items-center gap-2">
        <input
          type="checkbox"
          checked={briefing.data.enabled}
          onChange={(e) => save.mutate({ enabled: e.target.checked, at })}
        />
        Morning briefing: today's calendar and tasks, every day at
        <input
          aria-label="Briefing time"
          type="time"
          className="rounded border border-slate-300 px-1 py-0.5"
          value={at}
          onChange={(e) =>
            e.target.value && save.mutate({ enabled: briefing.data.enabled, at: e.target.value })
          }
        />
      </label>
      <ErrorText error={save.error} />
    </div>
  );
}

export default function MessagingSettings() {
  const config = useQuery({ queryKey: ["messaging-config"], queryFn: jarvis.messagingConfig });
  if (!config.data) return <ErrorText error={config.error} />;
  return (
    <>
      <WhatsAppCard config={config.data} />
      <NotificationsCard config={config.data} />
    </>
  );
}
