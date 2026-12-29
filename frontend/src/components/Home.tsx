import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useState } from "react";
import { Link, useNavigate } from "react-router";

import ChildRequestsCard from "./ChildRequests";
import RemindersCard from "./Reminders";
import { TaskListView, TaskSheet } from "./tasks";
import { Card, ErrorText, Spinner } from "./ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Member, ReminderItem, Task, WeekPlan } from "../types/api";

/*
 * Home: Jarvis's summary of your day (each part a link to its page), a box to ask Jarvis,
 * and the rest of today and tomorrow. Built from the week plan (calendar, lifts, dinners),
 * your tasks and your reminders: no model call, so it's instant. What needs a parent
 * (children's requests, tasks to check) comes next. Computers add a second column: what
 * needs you, your tasks, the week at a glance and reminders.
 */

const EVERYONE = "Everyone";
const DOTS = ["bg-teal-500", "bg-pink-500", "bg-violet-500", "bg-indigo-500", "bg-amber-500"];
const CLOSED: Task["status"][] = ["completed", "cancelled", "archived"];

function iso(day: Date): string {
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
}

function hhmm(value: string): string {
  return new Date(value).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
}

function firstName(name: string): string {
  return name.trim().split(/\s+/)[0] ?? name;
}

function same(a: string, b: string): boolean {
  return a.trim().toLowerCase() === b.trim().toLowerCase();
}

interface Item {
  key: string;
  time: string | null; // HH:MM, or null for all day / dinner
  sortAt: string; // for ordering: all day first, dinner at 19:00
  title: string;
  dot: string;
  tag?: string;
  tagTone?: "you" | "warn" | "plain";
  to: string;
}

function dayItems(
  week: WeekPlan | undefined,
  day: string,
  me: string,
  adults: Set<string>,
  tasks: Task[],
  reminders: ReminderItem[],
): Item[] {
  const items: Item[] = [];
  if (week) {
    const dotOf = (person: string) =>
      person === EVERYONE
        ? "bg-slate-400"
        : (DOTS[Math.max(0, week.people.indexOf(person)) % DOTS.length] ?? "bg-slate-400");
    const lifts = week.lifts.filter((l) => l.day === day);
    for (const cell of week.cells.filter((c) => c.day === day)) {
      for (const e of cell.events) {
        const named =
          cell.person !== EVERYONE && !e.title.toLowerCase().includes(cell.person.toLowerCase());
        const needsLift =
          !e.all_day &&
          e.location !== "" &&
          cell.person !== EVERYONE &&
          !adults.has(cell.person.toLowerCase()) &&
          !lifts.some((l) => same(l.person, cell.person));
        items.push({
          key: `e-${cell.person}-${e.start}-${e.title}`,
          time: e.all_day ? null : hhmm(e.start),
          sortAt: e.all_day ? "00:00" : hhmm(e.start),
          title: named ? `${cell.person} · ${e.title}` : e.title,
          dot: dotOf(cell.person),
          tag: needsLift ? "No driver" : undefined,
          tagTone: "warn",
          to: "/week",
        });
      }
    }
    for (const lift of lifts) {
      items.push({
        key: `l-${lift.kind}-${lift.person}`,
        time: lift.time || null,
        sortAt: lift.time || "12:00",
        title: `${lift.kind === "pick-up" ? "Pick up" : "Drop off"} ${lift.person}`,
        dot: dotOf(lift.person),
        tag: same(lift.driver, me) ? "You" : lift.driver,
        tagTone: same(lift.driver, me) ? "you" : "plain",
        to: "/week",
      });
    }
    const meal = week.meals.find((m) => m.day === day);
    if (meal) {
      items.push({
        key: "dinner",
        time: null,
        sortAt: "19:00",
        title: `Dinner: ${meal.dinner}`,
        dot: "bg-green-500",
        tag: meal.cook || undefined,
        tagTone: "plain",
        to: "/week",
      });
    }
  }
  for (const task of tasks) {
    if (task.due_at && iso(new Date(task.due_at)) === day) {
      items.push({
        key: `t-${task.id}`,
        time: hhmm(task.due_at),
        sortAt: hhmm(task.due_at),
        title: task.title,
        dot: "bg-pink-500",
        tag: "Task",
        tagTone: "plain",
        to: "/tasks",
      });
    }
  }
  for (const reminder of reminders) {
    if (reminder.mine && iso(new Date(reminder.remind_at)) === day && reminder.text) {
      items.push({
        key: `r-${reminder.id}`,
        time: hhmm(reminder.remind_at),
        sortAt: hhmm(reminder.remind_at),
        title: reminder.text,
        dot: "bg-indigo-400",
        tag: "Reminder",
        tagTone: "plain",
        to: "/dashboard",
      });
    }
  }
  return items.sort((a, b) => a.sortAt.localeCompare(b.sortAt));
}

function Tag({ item }: { item: Item }) {
  if (!item.tag) return null;
  const tone =
    item.tag === "No driver"
      ? "font-semibold text-red-600"
      : item.tagTone === "you"
        ? "font-semibold text-amber-700"
        : "text-slate-500";
  return <span className={`shrink-0 text-xs ${tone}`}>{item.tag}</span>;
}

function ItemRow({ item }: { item: Item }) {
  return (
    <Link
      to={item.to}
      className="flex min-h-12 items-center gap-3 border-b border-slate-100 px-4 py-2 last:border-0"
    >
      <span className="w-11 shrink-0 text-sm font-semibold text-slate-900">{item.time ?? ""}</span>
      <span className={`h-2 w-2 shrink-0 rounded-full ${item.dot}`} aria-hidden="true" />
      <span className="min-w-0 flex-1 text-[15px] text-slate-800">{item.title}</span>
      <Tag item={item} />
    </Link>
  );
}

function Highlight({ to, tone, children }: { to: string; tone: string; children: ReactNode }) {
  return (
    <Link to={to} className={`font-semibold underline decoration-1 underline-offset-[3px] ${tone}`}>
      {children}
    </Link>
  );
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** Each day of this week: what's on, dinner, and lifts still needing a driver. */
function WeekGlance({ week, adults, me }: { week: WeekPlan; adults: Set<string>; me: string }) {
  const today = iso(new Date());
  return (
    <section
      aria-labelledby="week-glance"
      className="rounded-2xl border border-slate-200 bg-white p-5"
    >
      <Link
        id="week-glance"
        to="/week"
        className="mb-2 block text-[15px] font-semibold text-slate-900 hover:underline"
      >
        This week
      </Link>
      <ul className="-mx-2">
        {week.days.map((day) => {
          const items = dayItems(week, day, me, adults, [], []);
          const things = items.filter((i) => i.key !== "dinner").length;
          const noDriver = items.filter((i) => i.tag === "No driver").length;
          const meal = week.meals.find((m) => m.day === day);
          return (
            <li key={day}>
              <Link
                to="/week"
                className={`flex items-center gap-3 rounded-lg px-2 py-1.5 text-sm hover:bg-slate-50 ${
                  day === today ? "bg-indigo-50" : ""
                }`}
              >
                <span
                  className={`w-10 shrink-0 font-semibold ${day === today ? "text-indigo-700" : "text-slate-700"}`}
                >
                  {new Date(`${day}T12:00:00`).toLocaleDateString("en-GB", { weekday: "short" })}
                </span>
                <span className="w-16 shrink-0 text-slate-500">
                  {things === 0 ? "–" : plural(things, "thing", "things")}
                </span>
                <span className="min-w-0 flex-1 truncate text-green-700">
                  {meal ? meal.dinner : ""}
                </span>
                {noDriver > 0 && (
                  <span className="shrink-0 text-xs font-semibold text-red-600">
                    {noDriver === 1 ? "No driver" : `${noDriver} no driver`}
                  </span>
                )}
              </Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function shortDue(due: string | null, today: string): { text: string; urgent: boolean } | null {
  if (!due) return null;
  const day = new Date(due);
  const key = iso(day);
  if (key < today) return { text: "overdue", urgent: true };
  if (key === today) return { text: "today", urgent: true };
  const days =
    (new Date(`${key}T12:00:00`).getTime() - new Date(`${today}T12:00:00`).getTime()) / 86_400_000;
  return {
    text:
      days < 7
        ? day.toLocaleDateString("en-GB", { weekday: "short" })
        : day.toLocaleDateString("en-GB", { day: "numeric", month: "short" }),
    urgent: false,
  };
}

/** A parent's to-check list: Inbox suggestions, document cards and finished jobs. */
function NeedsYou({ inbox, reviewable }: { inbox: number; reviewable: Task[] }) {
  const queryClient = useQueryClient();
  const cards = useQuery({ queryKey: ["documents", "cards"], queryFn: jarvis.documentCards });
  const toConfirm = (cards.data?.cards ?? []).filter((c) => c.status === "suggested").length;
  const approve = useMutation({
    mutationFn: (taskId: string) => jarvis.reviewTask(taskId, true),
    onSuccess: () => queryClient.invalidateQueries({ predicate: (q) => q.queryKey[0] === "tasks" }),
  });
  if (inbox === 0 && toConfirm === 0 && reviewable.length === 0) return null;
  return (
    <section
      aria-labelledby="needs-you"
      className="space-y-2.5 rounded-2xl border border-amber-200 bg-amber-50 p-5"
    >
      <h2 id="needs-you" className="text-[15px] font-semibold text-slate-900">
        Needs you
      </h2>
      {inbox > 0 && (
        <div className="flex items-center justify-between gap-3 text-sm text-slate-800">
          <span>{plural(inbox, "suggestion", "suggestions")} from the family email</span>
          <Link to="/inbox" className="font-medium text-indigo-700 hover:underline">
            Review
          </Link>
        </div>
      )}
      {reviewable.map((task) => (
        <div
          key={task.id}
          className="flex items-center justify-between gap-3 text-sm text-slate-800"
        >
          <span className="min-w-0">
            {firstName(task.assignees[0]?.name ?? task.assignee_name ?? "Someone")} finished “
            {task.title}”
          </span>
          <button
            type="button"
            disabled={approve.isPending}
            onClick={() => approve.mutate(task.id)}
            className="shrink-0 font-medium text-indigo-700 hover:underline disabled:opacity-50"
          >
            Approve
          </button>
        </div>
      ))}
      {toConfirm > 0 && (
        <div className="flex items-center justify-between gap-3 text-sm text-slate-800">
          <span>{plural(toConfirm, "document card", "document cards")} to confirm</span>
          <Link
            to="/knowledge?section=documents"
            className="font-medium text-indigo-700 hover:underline"
          >
            Open
          </Link>
        </div>
      )}
      <ErrorText error={approve.error} />
    </section>
  );
}

/** Your open tasks, ticked off in place; the full list is on Tasks. */
function YourTasks({ tasks, isChild, today }: { tasks: Task[]; isChild: boolean; today: string }) {
  const queryClient = useQueryClient();
  const [adding, setAdding] = useState(false);
  const done = useMutation({
    mutationFn: (taskId: string) => jarvis.setTaskStatus(taskId, "completed"),
    onSuccess: () => queryClient.invalidateQueries({ predicate: (q) => q.queryKey[0] === "tasks" }),
  });
  const { membership } = useAuth();
  const shown = tasks.slice(0, 6);
  // The family's lists exist once someone has opened Tasks; make sure of them first.
  const lists = useQuery({
    queryKey: ["tasks", "lists", "home", membership?.tenant_id],
    queryFn: async () => {
      await jarvis.ensureDefaultLists();
      return jarvis.listTaskLists();
    },
    enabled: adding,
  });
  const members = useQuery({ queryKey: ["members"], queryFn: jarvis.listMembers, enabled: adding });

  /** As on the Tasks page: a lone child's own list, my list for me alone, else the family's. */
  function listFor(chosen: string[]) {
    const all = lists.data ?? [];
    const mine = all.find((l) => l.owner_membership_id === membership?.membership_id);
    const family = all.find((l) => l.visibility === "family_shared" && l.can_write);
    const who = (members.data ?? []).filter((m) => chosen.includes(m.membership_id));
    if (who.length === 1 && who[0]?.is_child) return undefined;
    if (who.every((m) => m.is_me)) return mine ?? family;
    return family;
  }
  return (
    <section
      aria-labelledby="your-tasks"
      className="rounded-2xl border border-slate-200 bg-white p-5"
    >
      <div className="mb-2 flex items-center justify-between">
        <h2 id="your-tasks" className="text-[15px] font-semibold text-slate-900">
          {isChild ? "Your jobs" : "Your tasks"}
        </h2>
        <button
          type="button"
          onClick={() => setAdding(true)}
          className="text-sm font-medium text-indigo-700 hover:underline"
        >
          + Add
        </button>
      </div>
      {tasks.length === 0 && (
        <p className="text-sm text-slate-500">
          {isChild ? "Nothing to do right now. Nice work!" : "Nothing for you right now."}
        </p>
      )}
      <ul>
        {shown.map((task) => {
          const due = shortDue(task.due_at, today);
          const others = task.assignees.filter(
            (p) => p.membership_id !== membership?.membership_id,
          );
          const waiting = task.status === "needs_review";
          return (
            <li key={task.id} className="flex items-center gap-2.5 py-1.5 text-sm">
              <button
                type="button"
                aria-label={`Mark “${task.title}” done`}
                disabled={!task.can_change_status || waiting || done.isPending}
                onClick={() => done.mutate(task.id)}
                className="h-[18px] w-[18px] shrink-0 rounded-[5px] border-2 border-slate-300 hover:border-indigo-500 disabled:opacity-40"
              />
              <Link to="/tasks" className="min-w-0 flex-1 truncate text-slate-800 hover:underline">
                {task.title}
                {others.length > 0 && (
                  <span className="text-slate-500">
                    {" "}
                    · with {others.map((p) => firstName(p.name)).join(", ")}
                  </span>
                )}
              </Link>
              {waiting ? (
                <span className="shrink-0 text-xs text-amber-700">waiting for a check</span>
              ) : (
                due && (
                  <span
                    className={`shrink-0 text-xs ${due.urgent ? "text-red-600" : "text-slate-500"}`}
                  >
                    {due.text}
                  </span>
                )
              )}
            </li>
          );
        })}
      </ul>
      {tasks.length > shown.length && (
        <Link className="mt-2 inline-block text-sm text-indigo-700 hover:underline" to="/tasks">
          All {tasks.length} {isChild ? "jobs" : "tasks"}
        </Link>
      )}
      <ErrorText error={done.error} />
      {adding && (
        <TaskSheet
          onClose={() => setAdding(false)}
          defaultPeople={membership ? [membership.membership_id] : []}
          listFor={listFor}
          ready={Boolean(lists.data && members.data)}
        />
      )}
    </section>
  );
}

export default function Home() {
  const { me, membership } = useAuth();
  const navigate = useNavigate();
  const [question, setQuestion] = useState("");
  const isChild = Boolean(membership?.is_child);
  const canReview = !isChild && Boolean(membership?.permissions.includes("tasks.assign"));
  const now = new Date();
  const today = iso(now);
  const tomorrowDate = new Date(now);
  tomorrowDate.setDate(now.getDate() + 1);
  const tomorrow = iso(tomorrowDate);
  const myName = firstName(me?.user.display_name ?? "");

  const thisWeek = useQuery({
    queryKey: ["plan", "week", today],
    queryFn: () => jarvis.weekPlan(today),
  });
  // Sunday: tomorrow is in next week's plan.
  const nextWeek = useQuery({
    queryKey: ["plan", "week", tomorrow],
    queryFn: () => jarvis.weekPlan(tomorrow),
    enabled: tomorrowDate.getDay() === 1,
  });
  const tasks = useQuery({
    queryKey: ["tasks", "home", membership?.membership_id],
    queryFn: () => jarvis.listTasks({ assigneeId: membership?.membership_id }),
    enabled: Boolean(membership),
  });
  const reminders = useQuery({ queryKey: ["reminders"], queryFn: jarvis.listReminders });
  const isGuardian = (membership?.guardian_of.length ?? 0) > 0;
  const toReview = useQuery({
    queryKey: ["tasks", "home", "review"],
    queryFn: () => jarvis.listTasks({ status: ["needs_review"] }),
    enabled: isGuardian,
  });
  const reviewable = toReview.data?.filter((t) => t.can_review) ?? [];
  const inbox = useQuery({
    queryKey: ["inbox", "items", "suggested"],
    queryFn: () => jarvis.inboxItems(),
    enabled: canReview,
  });
  const members = useQuery({ queryKey: ["members"], queryFn: jarvis.listMembers });

  const adults = new Set(
    (members.data ?? [])
      .filter((m: Member) => !m.is_child)
      .map((m: Member) => firstName(m.display_name).toLowerCase()),
  );
  const open = (tasks.data ?? []).filter((t) => !CLOSED.includes(t.status));
  const dueToday = open.filter((t) => t.due_at && iso(new Date(t.due_at)) === today).length;
  const overdue = open.filter(
    (t) => t.due_at && new Date(t.due_at) < now && iso(new Date(t.due_at)) !== today,
  ).length;
  const nowHHMM = hhmm(now.toISOString());
  const todays = dayItems(thisWeek.data, today, myName, adults, open, reminders.data ?? []).filter(
    // Past events drop off; an open task stays until it is done.
    (i) => i.time === null || i.time >= nowHHMM || i.tag === "Task",
  );
  const tomorrows = dayItems(
    tomorrowDate.getDay() === 1 ? nextWeek.data : thisWeek.data,
    tomorrow,
    myName,
    adults,
    open,
    reminders.data ?? [],
  );
  const myLift = thisWeek.data?.lifts.find(
    (l) => l.day === today && same(l.driver, myName) && (!l.time || l.time >= nowHHMM),
  );
  const nextThing = todays.find((i) => i.time !== null && i.time >= nowHHMM);
  const dinner = thisWeek.data?.meals.find((m) => m.day === today);
  const waiting = inbox.data?.length ?? 0;
  const hour = now.getHours();
  const hello = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";

  function ask(text: string) {
    const clean = text.trim();
    if (!clean) return;
    navigate(`/chat?draft=${encodeURIComponent(clean)}&send=1`);
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    ask(question);
  }

  const taskWord = isChild ? ["job", "jobs"] : ["task", "tasks"];
  const taskBits = [
    plural(open.length, taskWord[0] ?? "task", taskWord[1] ?? "tasks") + " open",
    dueToday > 0 ? `${dueToday} due today` : null,
    overdue > 0 ? `${overdue} overdue` : null,
  ].filter(Boolean);

  return (
    <div className="md:grid md:grid-cols-[minmax(0,1fr)_380px] md:items-start md:gap-8">
      <div className="space-y-4 pb-2 md:space-y-5">
        <p className="hidden text-sm font-medium text-slate-500 md:block">
          {now.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" })} ·{" "}
          {hhmm(now.toISOString())}
        </p>

        <section aria-label="Your day" className="space-y-2.5">
          <h1 className="text-[28px] font-bold tracking-tight text-slate-900 md:text-4xl">
            {hello}, {myName}
            {isChild ? "!" : "."}
          </h1>
          <p className="text-lg leading-relaxed text-slate-600 md:max-w-2xl md:text-xl">
            {myLift ? (
              <>
                You're {myLift.kind === "pick-up" ? "picking up" : "dropping off"}{" "}
                <Highlight to="/week" tone="text-teal-600">
                  {myLift.person}
                  {myLift.time ? ` at ${myLift.time}` : ""}
                </Highlight>
                {myLift.place ? ` (${myLift.place})` : ""}.{" "}
              </>
            ) : nextThing ? (
              <>
                Next:{" "}
                <Highlight to={nextThing.to} tone="text-teal-600">
                  {nextThing.title} at {nextThing.time}
                </Highlight>
                .{" "}
              </>
            ) : (
              <>Nothing else in the calendar today. </>
            )}
            {dinner ? (
              <>
                <Highlight to="/week" tone="text-violet-600">
                  {dinner.cook
                    ? `${dinner.cook} is cooking ${dinner.dinner}`
                    : `Dinner is ${dinner.dinner}`}
                </Highlight>
                .{" "}
              </>
            ) : (
              !isChild && (
                <>
                  <Highlight to="/week" tone="text-violet-600">
                    Dinner isn't planned yet
                  </Highlight>
                  .{" "}
                </>
              )
            )}
            {waiting > 0 && (
              <>
                <Highlight to="/inbox" tone="text-amber-700">
                  {plural(waiting, "thing", "things")}
                </Highlight>{" "}
                {waiting === 1 ? "is" : "are"} waiting for you to check, and you have{" "}
              </>
            )}
            {waiting === 0 && <>You have </>}
            <Highlight to="/tasks" tone="text-pink-600">
              {taskBits.join(", ")}
            </Highlight>
            .
          </p>
        </section>

        <form
          aria-label="Ask Jarvis anything"
          onSubmit={onSubmit}
          className="flex items-center gap-2 rounded-3xl border border-slate-300 bg-white py-1.5 pr-1.5 pl-4"
        >
          <label htmlFor="ask-jarvis" className="sr-only">
            Ask Jarvis
          </label>
          <input
            id="ask-jarvis"
            className="h-11 min-w-0 flex-1 bg-transparent text-[17px] text-slate-900 outline-none placeholder:text-slate-400"
            placeholder="Ask Jarvis anything…"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            enterKeyHint="send"
          />
          <button
            type={question.trim() ? "submit" : "button"}
            aria-label={question.trim() ? "Ask" : "Speak to Jarvis"}
            onClick={question.trim() ? undefined : () => navigate("/chat")}
            className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-indigo-600 text-white"
          >
            {question.trim() ? (
              <svg
                width="20"
                height="20"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.5"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M12 19V5M5 12l7-7 7 7" />
              </svg>
            ) : (
              <svg
                width="22"
                height="22"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <rect x="9" y="3" width="6" height="11" rx="3" />
                <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
              </svg>
            )}
          </button>
        </form>

        <div
          aria-label="Ideas"
          className="-mx-4 flex gap-2 overflow-x-auto px-4 [scrollbar-width:none]"
        >
          {["Who's driving tomorrow?", "Plan the week", "What's on this weekend?"].map((idea) => (
            <button
              key={idea}
              type="button"
              onClick={() => ask(idea)}
              className="h-9 shrink-0 rounded-full border border-slate-300 bg-white px-3.5 text-sm text-slate-700"
            >
              {idea}
            </button>
          ))}
        </div>

        <div className="space-y-3 md:grid md:grid-cols-2 md:items-start md:gap-4 md:space-y-0">
          <section
            aria-label="The rest of today"
            className="overflow-hidden rounded-2xl border border-slate-200 bg-white"
          >
            <h2 className="px-4 pt-3 pb-1 text-xs font-semibold tracking-wider text-slate-500 uppercase">
              Rest of today
            </h2>
            {todays.length === 0 && (
              <p className="px-4 pb-3 text-[15px] text-slate-500">Nothing else today.</p>
            )}
            {todays.map((item) => (
              <ItemRow key={item.key} item={item} />
            ))}
          </section>
          <section
            aria-label="Tomorrow"
            className="overflow-hidden rounded-2xl border border-slate-200 bg-white"
          >
            <h2 className="px-4 pt-3 pb-1 text-xs font-semibold tracking-wider text-slate-500 uppercase">
              Tomorrow · {tomorrowDate.toLocaleDateString("en-GB", { weekday: "long" })}
            </h2>
            {tomorrows.length === 0 && (
              <p className="px-4 pb-3 text-[15px] text-slate-500">Nothing planned yet.</p>
            )}
            {tomorrows.map((item) => (
              <ItemRow key={item.key} item={item} />
            ))}
          </section>
        </div>

        <ChildRequestsCard />
        {/* Phones; computers check these in "Needs you". */}
        {reviewable.length > 0 && (
          <div className="md:hidden">
            <Card title="Waiting for you to check">
              <TaskListView tasks={reviewable} showList empty="" />
            </Card>
          </div>
        )}
      </div>

      <aside aria-label="More for today" className="hidden space-y-5 md:block">
        {canReview && <NeedsYou inbox={waiting} reviewable={reviewable} />}
        {tasks.isPending ? <Spinner /> : <YourTasks tasks={open} isChild={isChild} today={today} />}
        <ErrorText error={tasks.error} />
        {thisWeek.data && <WeekGlance week={thisWeek.data} adults={adults} me={myName} />}
        <RemindersCard />
      </aside>
    </div>
  );
}
