import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { Member, Task, TaskList } from "../types/api";
import { useAuth } from "../stores/auth";
import EmailPanel from "./InboxEmail";
import { Button, ErrorText } from "./ui";

const REPEATS: { label: string; rule: string }[] = [
  { label: "Doesn't repeat", rule: "" },
  { label: "Every day", rule: "FREQ=DAILY" },
  { label: "Every week", rule: "FREQ=WEEKLY" },
  { label: "Every month", rule: "FREQ=MONTHLY" },
];

function describeRule(rule: string | null): string | null {
  if (!rule) return null;
  if (rule.startsWith("FREQ=DAILY")) return "daily";
  if (rule.startsWith("FREQ=WEEKLY")) return "weekly";
  if (rule.startsWith("FREQ=MONTHLY")) return "monthly";
  if (rule.startsWith("FREQ=YEARLY")) return "yearly";
  return "repeats";
}

function formatDue(iso: string | null): string | null {
  if (!iso) return null;
  return new Date(iso).toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Invalidate everything task-shaped after a change. */
function useTaskInvalidation() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ predicate: (q) => q.queryKey[0] === "tasks" });
}

function TaskHistory({ task }: { task: Task }) {
  const invalidate = useTaskInvalidation();
  const history = useQuery({
    queryKey: ["tasks", "history", task.id],
    queryFn: () => jarvis.taskHistory(task.id),
  });
  const [note, setNote] = useState("");
  const addNote = useMutation({
    mutationFn: () => jarvis.addTaskNote(task.id, note),
    onSuccess: () => {
      setNote("");
      void invalidate();
    },
  });

  return (
    <div className="mt-3 space-y-2 border-t border-slate-100 pt-3 text-sm">
      <ul className="space-y-1 text-slate-600">
        {history.data?.map((e) => (
          <li key={e.id}>
            <span className="font-medium">{e.member_name}</span>{" "}
            {e.event_type === "note"
              ? `wrote: “${e.note ?? ""}”`
              : e.event_type === "status_changed"
                ? `marked it ${e.to_status?.replace("_", " ") ?? ""}${e.note ? ` (“${e.note}”)` : ""}`
                : e.event_type === "reviewed"
                  ? e.to_status === "completed"
                    ? "approved it"
                    : "sent it back"
                  : e.event_type}{" "}
            <span className="text-slate-400">{new Date(e.created_at).toLocaleString()}</span>
          </li>
        ))}
      </ul>
      <form
        className="flex gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (note.trim()) addNote.mutate();
        }}
      >
        <input
          aria-label="Add a note"
          className="flex-1 rounded-lg border border-slate-300 px-2 py-1"
          placeholder="Add a note…"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
        <Button variant="secondary" type="submit" disabled={addNote.isPending}>
          Add
        </Button>
      </form>
    </div>
  );
}

export function TaskItem({ task, showList = false }: { task: Task; showList?: boolean }) {
  const invalidate = useTaskInvalidation();
  const { membership } = useAuth();
  const [open, setOpen] = useState(false);
  const [showEmail, setShowEmail] = useState(false);
  // Parents can read the email a task came from (it's read from the mailbox when opened).
  const fromEmail = task.inbox_source === "email" && task.inbox_item_id && !membership?.is_child;
  const status = useMutation({
    mutationFn: (next: Task["status"]) => jarvis.setTaskStatus(task.id, next),
    onSuccess: () => invalidate(),
  });
  const review = useMutation({
    mutationFn: (approve: boolean) => jarvis.reviewTask(task.id, approve),
    onSuccess: () => invalidate(),
  });
  const busy = status.isPending || review.isPending;
  const finished = task.status === "completed";
  const repeat = describeRule(task.recurrence_rule);
  const due = formatDue(task.due_at);

  return (
    <li className="rounded-lg border border-slate-200 bg-white p-3" data-testid="task-item">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <button
            className={`text-left font-medium ${finished ? "text-slate-400 line-through" : ""}`}
            onClick={() => setOpen((v) => !v)}
          >
            {task.title}
          </button>
          <p className="mt-0.5 text-xs text-slate-500">
            {[
              showList ? task.list_name : null,
              task.assignee_name ? `for ${task.assignee_name}` : null,
              due ? `due ${due}` : null,
              repeat,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
          {task.description && (
            <p
              className={`mt-1 whitespace-pre-wrap text-sm text-slate-600 ${open ? "" : "line-clamp-2"}`}
            >
              {task.description}
            </p>
          )}
          {fromEmail && (
            <button
              type="button"
              className="mt-1 text-xs text-indigo-600 underline"
              onClick={() => setShowEmail((v) => !v)}
            >
              {showEmail ? "Hide email" : "View email"}
            </button>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap justify-end gap-2">
          {task.status === "needs_review" && task.can_review && (
            <>
              <Button disabled={busy} onClick={() => review.mutate(true)}>
                Approve
              </Button>
              <Button variant="secondary" disabled={busy} onClick={() => review.mutate(false)}>
                Send back
              </Button>
            </>
          )}
          {task.status === "needs_review" && !task.can_review && (
            <span className="rounded-full bg-amber-100 px-2 py-1 text-xs text-amber-800">
              Waiting for a parent to check
            </span>
          )}
          {finished && (
            <span className="rounded-full bg-emerald-100 px-2 py-1 text-xs text-emerald-800">
              Done ✓
            </span>
          )}
          {finished && task.can_change_status && (
            <Button
              variant="secondary"
              disabled={busy}
              onClick={() => status.mutate("in_progress")}
            >
              Reopen
            </Button>
          )}
          {!finished && task.status !== "needs_review" && task.can_change_status && (
            <Button disabled={busy} onClick={() => status.mutate("completed")}>
              Done
            </Button>
          )}
        </div>
      </div>
      {showEmail && task.inbox_item_id && (
        <div className="mt-2">
          <EmailPanel itemId={task.inbox_item_id} />
        </div>
      )}
      <ErrorText error={status.error ?? review.error} />
      {open && <TaskHistory task={task} />}
    </li>
  );
}

export function TaskListView({
  tasks,
  empty,
  showList,
}: {
  tasks: Task[] | undefined;
  empty: string;
  showList?: boolean;
}) {
  if (!tasks) return null;
  if (tasks.length === 0) return <p className="text-sm text-slate-500">{empty}</p>;
  return (
    <ul className="space-y-2">
      {tasks.map((t) => (
        <TaskItem key={t.id} task={t} showList={showList} />
      ))}
    </ul>
  );
}

export function NewTaskForm({
  list,
  members,
  canAssign,
  defaultAssignee,
}: {
  list?: TaskList;
  members: Member[];
  canAssign: boolean;
  defaultAssignee?: string;
}) {
  const invalidate = useTaskInvalidation();
  const [title, setTitle] = useState("");
  const [assignee, setAssignee] = useState(defaultAssignee ?? "");
  const [due, setDue] = useState("");
  const [repeat, setRepeat] = useState("");
  const create = useMutation({
    mutationFn: () =>
      jarvis.createTask({
        list_id: list?.id,
        title,
        assignee_membership_id: assignee || undefined,
        due_at: due ? new Date(due).toISOString() : undefined,
        recurrence_rule: repeat || undefined,
      }),
    onSuccess: () => {
      setTitle("");
      setDue("");
      setRepeat("");
      void invalidate();
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (title.trim()) create.mutate();
  }

  return (
    <form className="space-y-2 rounded-lg bg-slate-50 p-3" onSubmit={onSubmit}>
      <div className="flex gap-2">
        <input
          aria-label="New task"
          className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
          placeholder={list ? `Add a task to ${list.name}…` : "Add a task…"}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
        />
        <Button type="submit" disabled={create.isPending || !title.trim()}>
          Add
        </Button>
      </div>
      <div className="flex flex-wrap gap-2 text-sm">
        {canAssign && (
          <select
            aria-label="Assign to"
            className="rounded-lg border border-slate-300 bg-white px-2 py-1"
            value={assignee}
            onChange={(e) => setAssignee(e.target.value)}
          >
            <option value="">Not assigned</option>
            {members.map((m) => (
              <option key={m.membership_id} value={m.membership_id}>
                {m.is_me ? `${m.display_name} (me)` : m.display_name}
              </option>
            ))}
          </select>
        )}
        <input
          aria-label="Due"
          type="datetime-local"
          className="rounded-lg border border-slate-300 bg-white px-2 py-1"
          value={due}
          onChange={(e) => setDue(e.target.value)}
        />
        <select
          aria-label="Repeat"
          className="rounded-lg border border-slate-300 bg-white px-2 py-1"
          value={repeat}
          onChange={(e) => setRepeat(e.target.value)}
          disabled={!due}
          title={due ? undefined : "Set a due date to repeat"}
        >
          {REPEATS.map((r) => (
            <option key={r.label} value={r.rule}>
              {r.label}
            </option>
          ))}
        </select>
      </div>
      <ErrorText error={create.error} />
    </form>
  );
}

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? "")
    .join("");
}

/** Today 18:00, tomorrow 18:00, or Saturday 10:00, as a datetime-local value. */
function whenValue(choice: "today" | "tomorrow" | "weekend"): string {
  const day = new Date();
  if (choice === "tomorrow") day.setDate(day.getDate() + 1);
  if (choice === "weekend") day.setDate(day.getDate() + ((6 - day.getDay() + 7) % 7 || 7));
  const pad = (n: number) => String(n).padStart(2, "0");
  const hour = choice === "weekend" ? "10:00" : "18:00";
  return `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}T${hour}`;
}

const WHENS = [
  { key: "today", label: "Today" },
  { key: "tomorrow", label: "Tomorrow" },
  { key: "weekend", label: "At the weekend" },
] as const;

/**
 * The phone's "New task" sheet: what, who it's for (faces, not a dropdown) and when
 * (one tap, or pick a date). `listFor` says where a task for that person goes.
 */
export function AddTaskSheet({
  members,
  canAssign,
  defaultAssignee,
  listFor,
  ready = true,
  onClose,
}: {
  members: Member[];
  canAssign: boolean;
  defaultAssignee?: string;
  listFor: (assignee: string) => TaskList | undefined;
  /** False while the lists are still loading: adding waits for them. */
  ready?: boolean;
  onClose: () => void;
}) {
  const invalidate = useTaskInvalidation();
  const [title, setTitle] = useState("");
  const [assignee, setAssignee] = useState(defaultAssignee ?? "");
  const [when, setWhen] = useState<string>("");
  const [due, setDue] = useState("");
  const [repeat, setRepeat] = useState("");
  const people = members.filter((m) => m.status === "active");
  const forName = people.find((m) => m.membership_id === assignee);
  const create = useMutation({
    mutationFn: () =>
      jarvis.createTask({
        list_id: listFor(assignee)?.id,
        title: title.trim(),
        assignee_membership_id: assignee || undefined,
        due_at: due ? new Date(due).toISOString() : undefined,
        recurrence_rule: (due && repeat) || undefined,
      }),
    onSuccess: () => {
      void invalidate();
      onClose();
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (title.trim() && ready) create.mutate();
  }

  const chip = (active: boolean) =>
    `h-9 shrink-0 rounded-full px-3.5 text-sm ${
      active
        ? "bg-indigo-600 font-semibold text-white"
        : "border border-slate-300 bg-white text-slate-700"
    }`;

  return (
    <div className="fixed inset-0 z-40 flex flex-col justify-end bg-black/40" onClick={onClose}>
      <form
        role="dialog"
        aria-label="New task"
        onSubmit={onSubmit}
        onClick={(e) => e.stopPropagation()}
        className="pb-safe max-h-[90dvh] space-y-4 overflow-y-auto rounded-t-3xl bg-white px-4 pt-3"
      >
        <div className="mx-auto h-1.5 w-10 rounded-full bg-slate-300" aria-hidden="true" />
        <div className="flex items-center justify-between">
          <button type="button" className="text-base text-indigo-600" onClick={onClose}>
            Cancel
          </button>
          <h2 className="text-base font-semibold text-slate-900">New task</h2>
          <span className="w-12" />
        </div>
        <input
          aria-label="What needs doing?"
          className="h-12 w-full rounded-xl border border-slate-300 bg-white px-3 text-[17px] text-slate-900"
          placeholder="What needs doing?"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          autoFocus
          enterKeyHint="done"
        />
        {canAssign && (
          <div className="space-y-2">
            <p className="text-xs font-semibold tracking-wide text-slate-500 uppercase">For</p>
            <div
              role="radiogroup"
              aria-label="For"
              className="-mx-4 flex gap-3 overflow-x-auto px-4"
            >
              {[...people.filter((m) => m.is_me), ...people.filter((m) => !m.is_me)].map((m) => (
                <button
                  key={m.membership_id}
                  type="button"
                  role="radio"
                  aria-checked={assignee === m.membership_id}
                  onClick={() => setAssignee(m.membership_id)}
                  className="flex w-14 shrink-0 flex-col items-center gap-1"
                >
                  <span
                    className={`flex h-12 w-12 items-center justify-center rounded-full text-sm font-semibold ${
                      assignee === m.membership_id
                        ? "bg-indigo-600 text-white ring-2 ring-indigo-300"
                        : "bg-slate-100 text-slate-700"
                    }`}
                  >
                    {initials(m.display_name)}
                  </span>
                  <span className="w-full truncate text-xs text-slate-700">
                    {m.is_me ? "Me" : m.display_name.split(" ")[0]}
                  </span>
                </button>
              ))}
              <button
                type="button"
                role="radio"
                aria-checked={assignee === ""}
                onClick={() => setAssignee("")}
                className="flex w-14 shrink-0 flex-col items-center gap-1"
              >
                <span
                  className={`flex h-12 w-12 items-center justify-center rounded-full text-lg ${
                    assignee === "" ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-500"
                  }`}
                >
                  ?
                </span>
                <span className="text-xs text-slate-700">Anyone</span>
              </button>
            </div>
          </div>
        )}
        <div className="space-y-2">
          <p className="text-xs font-semibold tracking-wide text-slate-500 uppercase">When</p>
          <div className="flex flex-wrap gap-2">
            {WHENS.map((w) => (
              <button
                key={w.key}
                type="button"
                aria-pressed={when === w.key}
                className={chip(when === w.key)}
                onClick={() => {
                  if (when === w.key) {
                    setWhen("");
                    setDue("");
                  } else {
                    setWhen(w.key);
                    setDue(whenValue(w.key));
                  }
                }}
              >
                {w.label}
              </button>
            ))}
            <button
              type="button"
              aria-pressed={when === "pick"}
              className={chip(when === "pick")}
              onClick={() => setWhen(when === "pick" ? "" : "pick")}
            >
              Pick a date
            </button>
          </div>
          {when === "pick" && (
            <input
              aria-label="Due"
              type="datetime-local"
              className="h-11 w-full rounded-xl border border-slate-300 bg-white px-3 text-base"
              value={due}
              onChange={(e) => setDue(e.target.value)}
            />
          )}
        </div>
        {due && (
          <label className="flex h-12 items-center justify-between rounded-xl bg-slate-50 px-3 text-base text-slate-900">
            Repeat
            <select
              aria-label="Repeat"
              className="bg-transparent text-right text-base text-slate-600"
              value={repeat}
              onChange={(e) => setRepeat(e.target.value)}
            >
              {REPEATS.map((r) => (
                <option key={r.label} value={r.rule}>
                  {r.label}
                </option>
              ))}
            </select>
          </label>
        )}
        <ErrorText error={create.error} />
        <button
          type="submit"
          disabled={create.isPending || !title.trim() || !ready}
          className="mb-3 h-12 w-full rounded-xl bg-indigo-600 text-base font-semibold text-white disabled:bg-indigo-300"
        >
          {create.isPending
            ? "Adding…"
            : forName && !forName.is_me
              ? `Add for ${forName.display_name.split(" ")[0]}`
              : "Add task"}
        </button>
      </form>
    </div>
  );
}
