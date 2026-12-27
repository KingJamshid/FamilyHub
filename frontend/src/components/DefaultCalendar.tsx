import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as jarvis from "../services/jarvis";
import { ErrorText } from "./ui";

/** Which family calendar Jarvis adds events to when nobody names one (parents only). */
export default function DefaultCalendar() {
  const queryClient = useQueryClient();
  const calendars = useQuery({
    queryKey: ["calendar", "writable"],
    queryFn: jarvis.writableCalendars,
  });
  const choose = useMutation({
    mutationFn: jarvis.setDefaultCalendar,
    onSuccess: (data) => queryClient.setQueryData(["calendar", "writable"], data),
  });
  const list = calendars.data ?? [];
  if (list.length < 2) return null; // nothing to choose (or a read-only calendar link)

  return (
    <div className="mt-5 border-t border-slate-100 pt-4">
      <h3 className="text-sm font-medium text-slate-800">Where new events go</h3>
      <p className="mb-3 mt-1 text-xs text-slate-500">
        When nobody says which calendar, Jarvis uses this one. It can still pick another when one
        clearly fits, and it always asks before adding.
      </p>
      <fieldset className="space-y-2" disabled={choose.isPending}>
        {list.map((c) => (
          <label key={c.key} className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name="default-calendar"
              checked={c.is_default}
              onChange={() => choose.mutate(c.key)}
            />
            <span className="font-medium">{c.name}</span>
          </label>
        ))}
      </fieldset>
      <ErrorText error={calendars.error ?? choose.error} />
    </div>
  );
}
