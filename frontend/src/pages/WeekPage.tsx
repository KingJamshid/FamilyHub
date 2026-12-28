import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";

import { Button, Card, ErrorText, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import type { WeekPlan, WeekPlanEvent } from "../types/api";

const EVERYONE = "Everyone";

function iso(day: Date): string {
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
}

function addDays(value: string, days: number): string {
  const day = new Date(`${value}T12:00:00`);
  day.setDate(day.getDate() + days);
  return iso(day);
}

function dayLabel(value: string, long = false): string {
  return new Date(`${value}T12:00:00`).toLocaleDateString(undefined, {
    weekday: long ? "long" : "short",
    day: "numeric",
    month: long ? "short" : undefined,
  });
}

function time(value: string): string {
  return new Date(value).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** A place's name, not its full address ("Boat Club, Thameside, Laleham, ..."). */
function placeName(location: string): string {
  return (location.split(/[,\n]/)[0] ?? "").trim();
}

interface Entry {
  text: string;
  kind: "event" | "lift";
}

/** One person's day: their events, then the lifts they're given or are doing. */
function entries(week: WeekPlan, person: string, day: string): Entry[] {
  const found: Entry[] = (
    week.cells.find((c) => c.person === person && c.day === day)?.events ?? []
  ).map((e: WeekPlanEvent) => ({
    kind: "event",
    // The place's name, not its full address.
    text: `${e.all_day ? "All day" : time(e.start)} ${e.title}${e.location ? ` @ ${placeName(e.location)}` : ""}`,
  }));
  const same = (a: string) => a.toLowerCase() === person.toLowerCase();
  for (const lift of week.lifts.filter((l) => l.day === day)) {
    const at = lift.time ? ` ${lift.time}` : "";
    if (same(lift.person)) {
      const label = lift.kind === "drop-off" ? "Drop-off" : "Pick-up";
      found.push({ kind: "lift", text: `🚗 ${label}${at}: ${lift.driver}` });
    } else if (same(lift.driver)) {
      const verb = lift.kind === "drop-off" ? "Drop off" : "Pick up";
      found.push({ kind: "lift", text: `🚗 ${verb} ${lift.person}${at}` });
    }
  }
  return found;
}

function EntryList({ items }: { items: Entry[] }) {
  return (
    <ul className="space-y-1">
      {items.map((item, n) => (
        <li
          key={n}
          className={`text-sm ${item.kind === "lift" ? "font-medium text-amber-700" : "text-slate-700"}`}
        >
          {item.text}
        </li>
      ))}
    </ul>
  );
}

function Dinner({ week, day }: { week: WeekPlan; day: string }) {
  const meal = week.meals.find((m) => m.day === day);
  if (!meal) return <span className="text-sm text-slate-400">–</span>;
  return (
    <span className="text-sm text-green-700">
      🍽 {meal.dinner}
      {meal.cook && <span className="text-xs text-green-600"> ({meal.cook})</span>}
    </span>
  );
}

/** Days across, a row per person (wide screens). */
function WeekGrid({ week }: { week: WeekPlan }) {
  return (
    <div className="hidden md:block">
      <table className="w-full table-fixed border-collapse" data-testid="week-grid">
        <thead>
          <tr>
            <th className="w-28" />
            {week.days.map((d) => (
              <th key={d} className="px-2 pb-2 text-left text-sm font-semibold text-slate-800">
                {dayLabel(d)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {week.people.map((person) => (
            <tr key={person} className="border-t border-slate-100 align-top">
              <th
                className={`py-2 pr-2 text-left text-sm font-semibold ${person === EVERYONE ? "text-slate-500" : "text-indigo-700"}`}
              >
                {person}
              </th>
              {week.days.map((d) => (
                <td key={d} className="border-l border-slate-100 px-2 py-2">
                  <EntryList items={entries(week, person, d)} />
                </td>
              ))}
            </tr>
          ))}
          <tr className="border-t border-slate-200 align-top">
            <th className="py-2 pr-2 text-left text-sm font-semibold text-green-700">Dinner</th>
            {week.days.map((d) => (
              <td key={d} className="border-l border-slate-100 px-2 py-2">
                <Dinner week={week} day={d} />
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}

/** A card per day (phones). */
function WeekDays({ week }: { week: WeekPlan }) {
  return (
    <div className="space-y-3 md:hidden">
      {week.days.map((d) => {
        const people = week.people
          .map((p) => ({ person: p, items: entries(week, p, d) }))
          .filter((p) => p.items.length > 0);
        return (
          <div key={d} className="rounded-lg border border-slate-200 p-3">
            <p className="mb-2 font-semibold text-slate-800">{dayLabel(d, true)}</p>
            {people.length === 0 && <p className="text-sm text-slate-400">Nothing planned.</p>}
            {people.map(({ person, items }) => (
              <div key={person} className="mb-2">
                <p className="text-xs font-semibold uppercase text-indigo-700">{person}</p>
                <EntryList items={items} />
              </div>
            ))}
            <Dinner week={week} day={d} />
          </div>
        );
      })}
    </div>
  );
}

export default function WeekPage() {
  const navigate = useNavigate();
  const [weekOf, setWeekOf] = useState<string | undefined>(undefined);
  const week = useQuery({
    queryKey: ["plan", "week", weekOf ?? "current"],
    queryFn: () => jarvis.weekPlan(weekOf),
  });
  const share = useMutation({ mutationFn: () => jarvis.shareWeekPlan(week.data?.week_start) });
  const download = useMutation({
    mutationFn: async () => {
      const blob = await jarvis.weekPlanPicture(week.data?.week_start);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `week-${week.data?.week_start ?? "plan"}.png`;
      link.click();
      URL.revokeObjectURL(link.href);
    },
  });
  const data = week.data;
  const start = data?.week_start;

  function plan() {
    const [firstDay, lastDay] = [data?.days[0], data?.days.at(-1)];
    if (!firstDay || !lastDay) return;
    const first = dayLabel(firstDay, true);
    const last = dayLabel(lastDay, true);
    const text =
      `Let's plan the week (${first} to ${last}). Look at the calendar and ask us who's ` +
      "doing each drop-off and pick-up that's needed, and what's for dinner each night.";
    navigate(`/chat?draft=${encodeURIComponent(text)}`);
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold text-slate-900">
          {start ? `Week of ${dayLabel(start, true)}` : "This week"}
        </h1>
        <div className="flex gap-2">
          <Button
            variant="secondary"
            disabled={!start}
            onClick={() => start && setWeekOf(addDays(start, -7))}
          >
            ← Previous
          </Button>
          <Button
            variant="secondary"
            disabled={!start}
            onClick={() => start && setWeekOf(addDays(start, 7))}
          >
            Next →
          </Button>
        </div>
      </div>

      {data?.can_change && (
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={plan}>Plan this week with Jarvis</Button>
          <Button
            variant="secondary"
            disabled={share.isPending || !data.family_group}
            onClick={() => share.mutate()}
          >
            {share.isPending ? "Posting…" : "Post to the family group"}
          </Button>
          <Button
            variant="secondary"
            disabled={download.isPending}
            onClick={() => download.mutate()}
          >
            Download picture
          </Button>
          {share.isSuccess && (
            <span role="status" className="text-sm text-green-700">
              Posted to {share.data.posted_to}.
            </span>
          )}
          {!data.family_group && (
            <span className="text-xs text-slate-500">
              To post it, add Jarvis's number to your family WhatsApp group and send a message
              there.
            </span>
          )}
        </div>
      )}
      <ErrorText error={share.error ?? download.error} />

      <Card>
        {week.isPending ? (
          <Spinner />
        ) : data ? (
          <>
            {!data.calendar_connected && (
              <p className="mb-3 text-sm text-amber-800">
                No family calendar is connected (Settings → Connections), so only lifts and dinners
                show.
              </p>
            )}
            {data.problems.map((p) => (
              <p key={p} className="mb-3 text-sm text-amber-800">
                Couldn't read: {p}
              </p>
            ))}
            <WeekGrid week={data} />
            <WeekDays week={data} />
            {data.notes && (
              <div className="mt-4 border-t border-slate-100 pt-3">
                <p className="text-sm font-semibold text-slate-800">Notes</p>
                <p className="whitespace-pre-wrap text-sm text-slate-700">{data.notes}</p>
              </div>
            )}
          </>
        ) : null}
        <ErrorText error={week.error} />
      </Card>
    </div>
  );
}
