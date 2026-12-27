import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as jarvis from "../services/jarvis";
import { Card, ErrorText } from "./ui";

/** Which of your own calendars Jarvis adds events to when you don't name one. */
export default function DefaultCalendarCard() {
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
  if (list.length === 0) return null; // nothing Jarvis can add to (feeds are read-only)

  return (
    <Card title="Where new events go">
      <p className="mb-3 text-sm text-slate-600">
        When you ask Jarvis to add something without saying which calendar, it uses this one. It can
        still pick another when one clearly fits (school events in a school calendar), and it always
        asks you to confirm before adding.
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
            <span>
              <span className="font-medium">{c.name}</span>{" "}
              <span className="text-xs text-slate-500">{c.account}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <ErrorText error={calendars.error ?? choose.error} />
    </Card>
  );
}
