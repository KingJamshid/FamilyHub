import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { ReminderItem, Repeat } from "../types/api";
import { Button, Card, ErrorText, Spinner } from "./ui";

const REPEAT_LABELS: Record<Repeat, string> = {
  none: "Once",
  daily: "Every day",
  weekdays: "Every weekday",
  weekly: "Every week",
  monthly: "Every month",
};

function inAnHour(): string {
  const d = new Date(Date.now() + 60 * 60 * 1000);
  d.setMinutes(0, 0, 0);
  // datetime-local wants local time without a zone: YYYY-MM-DDTHH:MM
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:00`;
}

function describe(r: ReminderItem): string {
  const when = new Date(r.remind_at).toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  const parts = [when];
  if (r.repeat !== "none") parts.push(REPEAT_LABELS[r.repeat].toLowerCase());
  if (!r.mine) parts.push(`for ${r.for_name}`);
  if (r.set_by_name !== "you") parts.push(`from ${r.set_by_name}`);
  return parts.join(" · ");
}

export default function RemindersCard() {
  const { membership, can, activeMembership } = useAuth();
  const queryClient = useQueryClient();
  const tenantId = activeMembership?.tenant_id;
  const canRemindOthers = can("tasks.assign") && !membership?.is_child;
  const [text, setText] = useState("");
  const [at, setAt] = useState(inAnHour);
  const [repeat, setRepeat] = useState<Repeat>("none");
  const [forId, setForId] = useState("");

  const reminders = useQuery({
    queryKey: ["reminders", tenantId],
    queryFn: jarvis.listReminders,
  });
  const members = useQuery({
    queryKey: ["members", tenantId],
    queryFn: jarvis.listMembers,
    enabled: canRemindOthers,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["reminders"] });
  const add = useMutation({
    mutationFn: () =>
      jarvis.createReminder({
        text: text.trim(),
        remind_at: new Date(at).toISOString(),
        repeat,
        for_membership_id: forId || undefined,
      }),
    onSuccess: () => {
      setText("");
      void refresh();
    },
  });
  const cancel = useMutation({ mutationFn: jarvis.cancelReminder, onSuccess: refresh });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (text.trim()) add.mutate();
  }

  const items = (reminders.data ?? []).filter((r) => r.kind !== "briefing");
  return (
    <Card title="Reminders">
      {reminders.isPending && <Spinner />}
      {items.length === 0 && !reminders.isPending && (
        <p className="text-sm text-slate-500">
          No reminders. Add one here, or ask Jarvis: “remind me at 5 to pick up Dan”.
        </p>
      )}
      <ul className="divide-y divide-slate-100">
        {items.map((r) => (
          <li
            key={r.id}
            className="flex items-start justify-between gap-3 py-2"
            data-testid="reminder"
          >
            <div>
              <p className="text-sm">{r.text ?? "Task reminder"}</p>
              <p className="text-xs text-slate-500">{describe(r)}</p>
            </div>
            <button
              className="shrink-0 text-sm text-red-600 hover:underline"
              onClick={() => cancel.mutate(r.id)}
              aria-label={`Cancel reminder ${r.text ?? ""}`}
            >
              Cancel
            </button>
          </li>
        ))}
      </ul>
      <form className="mt-4 space-y-2" onSubmit={onSubmit}>
        <input
          aria-label="Reminder"
          className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          placeholder="Remind me to…"
          value={text}
          onChange={(e) => setText(e.target.value)}
          maxLength={300}
        />
        <div className="flex flex-wrap gap-2">
          <input
            aria-label="When"
            type="datetime-local"
            className="rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
            value={at}
            onChange={(e) => setAt(e.target.value)}
            required
          />
          <select
            aria-label="Repeat"
            className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm"
            value={repeat}
            onChange={(e) => setRepeat(e.target.value as Repeat)}
          >
            {Object.entries(REPEAT_LABELS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          {canRemindOthers && (
            <select
              aria-label="For"
              className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm"
              value={forId}
              onChange={(e) => setForId(e.target.value)}
            >
              <option value="">For me</option>
              {(members.data ?? [])
                .filter((m) => !m.is_me && m.status === "active")
                .map((m) => (
                  <option key={m.membership_id} value={m.membership_id}>
                    For {m.display_name}
                  </option>
                ))}
            </select>
          )}
          <Button type="submit" disabled={add.isPending || !text.trim()}>
            Add reminder
          </Button>
        </div>
        <ErrorText error={add.error ?? cancel.error ?? reminders.error} />
      </form>
    </Card>
  );
}
