import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import { Button, ErrorText } from "./ui";

const UK = "Europe/London";

/** UK time first, then this device's zone, then every other zone. */
function zones(): string[] {
  const here = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const all =
    typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [UK, "UTC"];
  return [...new Set([UK, here, "UTC", ...all])];
}

function label(zone: string): string {
  return zone === UK ? "UK time (Europe/London)" : zone.replace(/_/g, " ");
}

function ZoneSelect({
  id,
  value,
  onChange,
}: {
  id: string;
  value: string;
  onChange: (zone: string) => void;
}) {
  const options = zones();
  return (
    <select
      id={id}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm"
    >
      {!options.includes(value) && <option value={value}>{label(value)}</option>}
      {options.map((z) => (
        <option key={z} value={z}>
          {label(z)}
        </option>
      ))}
    </select>
  );
}

/** The family's time zone, and (ticked) everyone's own: reminders, the week and every time
 * Jarvis shows follow it. */
export function FamilyTimeZone({ current }: { current: string }) {
  const queryClient = useQueryClient();
  const { reload } = useAuth();
  const [zone, setZone] = useState(current);
  const [everyone, setEveryone] = useState(true);
  const save = useMutation({
    mutationFn: () => jarvis.setFamilyTimezone(zone, everyone),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["tenant"] });
      await reload();
    },
  });
  return (
    <div className="space-y-2 py-2">
      <label htmlFor="family-zone" className="block text-sm text-slate-500">
        Time zone
      </label>
      <ZoneSelect id="family-zone" value={zone} onChange={setZone} />
      <label className="flex items-center gap-2 text-sm text-slate-700">
        <input type="checkbox" checked={everyone} onChange={(e) => setEveryone(e.target.checked)} />
        Use this for everyone in the family
      </label>
      <div className="flex items-center gap-3">
        <Button
          type="button"
          variant="secondary"
          disabled={save.isPending || (zone === current && !everyone)}
          onClick={() => save.mutate()}
        >
          {save.isPending ? "Saving…" : "Save time zone"}
        </Button>
        {save.isSuccess && (
          <span role="status" className="text-sm text-green-700">
            Saved{everyone ? " for everyone" : ""}.
          </span>
        )}
      </div>
      <ErrorText error={save.error} />
    </div>
  );
}

/** The person's own time zone (their reminders, and times shown to them). */
export function MyTimeZone({ current }: { current: string }) {
  const { reload } = useAuth();
  const [zone, setZone] = useState(current);
  const save = useMutation({
    mutationFn: (value: string) => jarvis.setMyTimezone(value),
    onSuccess: () => reload(),
  });
  return (
    <div className="flex items-center justify-between gap-3 py-2 text-sm">
      <label htmlFor="my-zone" className="text-slate-500">
        Time zone
      </label>
      <div className="w-56">
        <ZoneSelect
          id="my-zone"
          value={zone}
          onChange={(value) => {
            setZone(value);
            save.mutate(value);
          }}
        />
        <ErrorText error={save.error} />
      </div>
    </div>
  );
}
