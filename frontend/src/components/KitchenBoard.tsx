import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { WeekPlan } from "../types/api";

/*
 * The kitchen board (/board): the family's day, readable across the room. The time,
 * what's next, dinner tonight, each person's day, the family jobs (tap when done) and
 * the next four days. Under the app's menu; always dark, sized from the window's width,
 * and kept awake while it shows. A screen in the house opens on it.
 */

const EVERYONE = "Everyone";
const COLOURS = ["#818cf8", "#c084fc", "#f472b6", "#2dd4bf", "#fbbf24", "#60a5fa"];

function iso(day: Date): string {
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
}

function hhmm(value: Date | string): string {
  return new Date(value).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
}

function placeName(location: string): string {
  return (location.split(/[,\n]/)[0] ?? "").trim();
}

function same(a: string, b: string): boolean {
  return a.trim().toLowerCase() === b.trim().toLowerCase();
}

interface Thing {
  key: string;
  at: string; // HH:MM, "00:00" for all day
  time: string;
  title: string;
  detail: string;
  warn: boolean;
}

/** Everything on one day for one person (or everyone: `person` null), in time order. */
function things(week: WeekPlan | undefined, day: string, person: string | null): Thing[] {
  if (!week) return [];
  const found: Thing[] = [];
  for (const cell of week.cells.filter((c) => c.day === day)) {
    if (person !== null && !same(cell.person, person)) continue;
    cell.events.forEach((e, n) => {
      const named =
        person === null &&
        cell.person !== EVERYONE &&
        !e.title.toLowerCase().includes(cell.person.toLowerCase());
      found.push({
        key: `e-${cell.person}-${n}`,
        at: e.all_day ? "00:00" : hhmm(e.start),
        time: e.all_day ? "All day" : hhmm(e.start),
        title: named ? `${cell.person} · ${e.title}` : e.title,
        detail: e.location ? placeName(e.location) : "",
        warn: false,
      });
    });
  }
  week.lifts
    .filter((l) => l.day === day)
    .forEach((l, n) => {
      const verb = l.kind === "pick-up" ? "Pick up" : "Drop off";
      if (person === null || same(l.person, person)) {
        found.push({
          key: `l-${n}`,
          at: l.time || "12:00",
          time: l.time,
          title:
            person === null ? `${verb} ${l.person}` : l.kind === "pick-up" ? "Pick-up" : "Drop-off",
          detail: l.driver ? `${l.driver} driving` : "No driver yet",
          warn: !l.driver,
        });
      } else if (same(l.driver, person)) {
        found.push({
          key: `d-${n}`,
          at: l.time || "12:00",
          time: l.time,
          title: `${verb} ${l.person}`,
          detail: l.place ? placeName(l.place) : "",
          warn: false,
        });
      }
    });
  return found.sort((a, b) => a.at.localeCompare(b.at));
}

function useNow(everyMs: number): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), everyMs);
    return () => window.clearInterval(timer);
  }, [everyMs]);
  return now;
}

/** Keep the screen on while this page shows (where the browser allows it). */
function useWakeLock(): void {
  useEffect(() => {
    let lock: { release: () => Promise<void> } | null = null;
    const nav = navigator as Navigator & {
      wakeLock?: { request: (type: "screen") => Promise<{ release: () => Promise<void> }> };
    };
    const request = () => {
      if (document.visibilityState !== "visible" || !nav.wakeLock) return;
      nav.wakeLock
        .request("screen")
        .then((l) => {
          lock = l;
        })
        .catch(() => undefined);
    };
    request();
    document.addEventListener("visibilitychange", request);
    return () => {
      document.removeEventListener("visibilitychange", request);
      void lock?.release().catch(() => undefined);
    };
  }, []);
}

function Board() {
  const queryClient = useQueryClient();
  const now = useNow(15_000);
  useWakeLock();
  const [ticking, setTicking] = useState<string | null>(null);
  useScreenManifest();
  const data = useQuery({
    queryKey: ["board"],
    queryFn: jarvis.board,
    refetchInterval: 120_000,
    retry: 2,
  });

  async function tick(id: string) {
    setTicking(id);
    try {
      await jarvis.setTaskStatus(id, "completed", "Ticked on the kitchen board");
    } finally {
      setTicking(null);
      void queryClient.invalidateQueries({ queryKey: ["board"] });
      void queryClient.invalidateQueries({ predicate: (q) => q.queryKey[0] === "tasks" });
    }
  }

  const board = data.data;
  const today = iso(now);
  const nowHHMM = hhmm(now);
  const weekFor = (day: string) => (board?.week.days.includes(day) ? board.week : board?.next_week);
  const everyoneToday = things(board?.week, today, null);
  const next = everyoneToday.find((t) => t.time !== "All day" && t.at >= nowHHMM);
  const meal = board?.week.meals.find((m) => m.day === today);
  const people = (board?.week.people ?? []).filter((p) => p !== EVERYONE);
  const coming = [1, 2, 3, 4].map((offset) => {
    const day = new Date(now);
    day.setDate(day.getDate() + offset);
    const key = iso(day);
    const items = things(weekFor(key), key, null);
    return {
      key,
      label: offset === 1 ? "Tomorrow" : day.toLocaleDateString("en-GB", { weekday: "long" }),
      text:
        items
          .filter((i) => !i.warn)
          .slice(0, 2)
          .map((i) => (i.time && i.time !== "All day" ? `${i.title} ${i.time}` : i.title))
          .join(" · ") || "Nothing planned",
      warn: items.filter((i) => i.warn).map((i) => `${i.title} ${i.time}: no driver yet`),
    };
  });

  return (
    <div className="grid h-full grid-cols-[minmax(0,31%)_minmax(0,1fr)] gap-[2em] overflow-hidden bg-[#0e1326] p-[2.2em] text-[#e2e8f0]">
      <div className="flex min-w-0 flex-col gap-[1.4em]">
        <div className="flex flex-col">
          <span className="text-[7.5em] leading-none font-bold tracking-[-0.04em] text-[#f8fafc]">
            {nowHHMM}
          </span>
          <span className="mt-[0.3em] text-[1.6em] font-medium text-[#94a3b8]">
            {now.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" })}
          </span>
        </div>
        <section
          aria-label="Next"
          className="flex flex-col gap-[0.4em] rounded-[1.4em] border-l-[0.4em] border-[#2dd4bf] bg-[#1a2140] px-[1.6em] py-[1.4em]"
        >
          <span className="text-[1em] font-semibold tracking-[0.08em] text-[#5eead4] uppercase">
            Next
          </span>
          <span className="text-[2.2em] leading-tight font-bold text-[#f8fafc]">
            {next ? next.title : "Nothing else today"}
          </span>
          {next && (
            <span className={`text-[1.4em] ${next.warn ? "text-[#fca5a5]" : "text-[#cbd5e1]"}`}>
              {[next.time, next.detail].filter(Boolean).join(" · ")}
            </span>
          )}
        </section>
        <section
          aria-label="Dinner tonight"
          className="flex flex-col gap-[0.3em] rounded-[1.4em] bg-[#13261c] px-[1.6em] py-[1.4em]"
        >
          <span className="text-[1em] font-semibold tracking-[0.08em] text-[#86efac] uppercase">
            Dinner tonight
          </span>
          <span className="text-[2em] font-bold text-[#f0fdf4]">
            {meal ? meal.dinner : "Not planned yet"}
          </span>
          {meal?.cook && <span className="text-[1.3em] text-[#bbf7d0]">{meal.cook} cooking</span>}
        </section>
        <span className="mt-auto text-[1em] text-[#64748b]">
          {board ? board.family_name : "Loading…"}
          {data.isError && " · can't reach Jarvis, showing the last update"}
        </span>
      </div>

      <div className="flex min-h-0 min-w-0 flex-col gap-[1.4em]">
        <div
          className="grid gap-[1em]"
          style={{ gridTemplateColumns: `repeat(${Math.max(1, people.length)}, minmax(0, 1fr))` }}
        >
          {people.map((person, n) => {
            const items = things(board?.week, today, person);
            const colour = COLOURS[n % COLOURS.length] ?? "#818cf8";
            return (
              <section
                key={person}
                aria-label={person}
                className="flex min-h-[16em] flex-col gap-[0.8em] rounded-[1.2em] bg-[#151b33] p-[1.2em]"
                style={{ borderTop: `0.3em solid ${colour}` }}
              >
                <div className="flex items-center gap-[0.7em]">
                  <span
                    className="flex h-[2.6em] w-[2.6em] items-center justify-center rounded-full text-[1.2em] font-extrabold text-[#0e1326]"
                    style={{ background: colour }}
                  >
                    {person.slice(0, 1).toUpperCase()}
                  </span>
                  <span className="truncate text-[1.6em] font-bold text-[#f8fafc]">{person}</span>
                </div>
                {items.length === 0 && (
                  <span className="text-[1.2em] text-[#64748b]">Nothing today</span>
                )}
                {items.map((item) => {
                  const current =
                    item === items.find((i) => i.at >= nowHHMM && i.time !== "All day");
                  const past = item.time !== "All day" && item.at < nowHHMM;
                  return (
                    <div
                      key={item.key}
                      className={`flex flex-col rounded-[0.7em] px-[0.7em] py-[0.5em] ${current ? "bg-[#1f2a52]" : ""} ${past ? "opacity-45" : ""}`}
                    >
                      <span
                        className={`text-[1.1em] font-bold ${current ? "text-[#a5b4fc]" : "text-[#94a3b8]"}`}
                      >
                        {item.time}
                      </span>
                      <span className="text-[1.25em] leading-snug">{item.title}</span>
                      {item.detail && (
                        <span
                          className={`text-[1em] ${item.warn ? "text-[#fca5a5]" : "text-[#94a3b8]"}`}
                        >
                          {item.detail}
                        </span>
                      )}
                    </div>
                  );
                })}
              </section>
            );
          })}
        </div>

        <div className="grid min-h-0 flex-1 grid-cols-2 gap-[1em]">
          <section
            aria-label="Family jobs"
            className="flex min-h-0 flex-col gap-[0.7em] overflow-hidden rounded-[1.2em] bg-[#151b33] px-[1.5em] py-[1.3em]"
          >
            <span className="text-[1.1em] font-semibold tracking-[0.06em] text-[#94a3b8] uppercase">
              Family jobs · tap when done
            </span>
            {board && board.jobs.length === 0 && (
              <span className="text-[1.3em] text-[#64748b]">No family jobs right now.</span>
            )}
            {board?.jobs.map((job) => (
              <button
                key={job.id}
                type="button"
                disabled={!job.can_tick || ticking !== null}
                onClick={() => void tick(job.id)}
                className="flex min-h-[2.8em] items-center gap-[0.9em] text-left"
              >
                <span
                  className={`flex h-[2.2em] w-[2.2em] shrink-0 items-center justify-center rounded-[0.6em] border-[0.15em] text-[1.2em] font-extrabold ${
                    job.done
                      ? "border-[#34d399] bg-[#34d399] text-[#0e1326]"
                      : "border-[#475569] text-transparent"
                  }`}
                >
                  ✓
                </span>
                <span
                  className={`min-w-0 flex-1 text-[1.35em] ${job.done ? "text-[#64748b] line-through" : "text-[#f1f5f9]"}`}
                >
                  {ticking === job.id ? "Ticking…" : job.title}
                </span>
                <span className="shrink-0 text-[1.05em] text-[#94a3b8]">
                  {job.people.join(", ") || "Anyone"}
                </span>
              </button>
            ))}
          </section>
          <section
            aria-label="Coming up"
            className="flex min-h-0 flex-col gap-[0.8em] overflow-hidden rounded-[1.2em] bg-[#151b33] px-[1.5em] py-[1.3em]"
          >
            <span className="text-[1.1em] font-semibold tracking-[0.06em] text-[#94a3b8] uppercase">
              Coming up
            </span>
            {coming.map((day) => (
              <div key={day.key} className="flex gap-[1em] text-[1.3em]">
                <b className="w-[6.5em] shrink-0 text-[#f8fafc]">{day.label}</b>
                <div className="flex min-w-0 flex-col">
                  <span className="text-[#e2e8f0]">{day.text}</span>
                  {day.warn.map((w) => (
                    <span key={w} className="text-[#fca5a5]">
                      {w}
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </section>
        </div>
      </div>
    </div>
  );
}

/** "Add to Home Screen" from here opens the board, not the Home page. */
function useScreenManifest(): void {
  useEffect(() => {
    const link = document.querySelector<HTMLLinkElement>('link[rel="manifest"]');
    const colour = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
    const before = [link?.getAttribute("href"), colour?.getAttribute("content")] as const;
    link?.setAttribute("href", "/screen.webmanifest");
    colour?.setAttribute("content", "#0e1326");
    return () => {
      if (before[0]) link?.setAttribute("href", before[0]);
      if (before[1]) colour?.setAttribute("content", before[1]);
    };
  }, []);
}

/** Sized from the window's width, so a small tablet and a big TV both fit. */
export default function KitchenBoard() {
  return (
    <div style={{ fontSize: "clamp(10px, 1vw, 24px)" }} className="h-full font-sans">
      <Board />
    </div>
  );
}
