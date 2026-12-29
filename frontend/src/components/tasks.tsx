import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { Task, TaskList } from "../types/api";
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
  const [editing, setEditing] = useState(false);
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
              task.assignees.length > 0
                ? `for ${task.assignees.map((p) => p.name.split(" ")[0]).join(", ")}`
                : task.assignee_name
                  ? `for ${task.assignee_name}`
                  : null,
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
          {task.can_edit && (
            <Button
              variant="secondary"
              aria-label={`Edit “${task.title}”`}
              onClick={() => setEditing(true)}
            >
              Edit
            </Button>
          )}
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
      {editing && <TaskSheet task={task} onClose={() => setEditing(false)} />}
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

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? "")
    .join("");
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

function localValue(day: Date): string {
  return `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}T${pad(day.getHours())}:${pad(day.getMinutes())}`;
}

/** Today 18:00, tomorrow 18:00, or Saturday 10:00, as a datetime-local value. */
function whenValue(choice: "today" | "tomorrow" | "weekend"): string {
  const day = new Date();
  if (choice === "tomorrow") day.setDate(day.getDate() + 1);
  if (choice === "weekend") day.setDate(day.getDate() + ((6 - day.getDay() + 7) % 7 || 7));
  day.setHours(choice === "weekend" ? 10 : 18, 0, 0, 0);
  return localValue(day);
}

const WHENS = [
  { key: "today", label: "Today" },
  { key: "tomorrow", label: "Tomorrow" },
  { key: "weekend", label: "At the weekend" },
] as const;

function firstName(name: string): string {
  return name.split(" ")[0] ?? name;
}

/**
 * Add or edit a task: what, who it's for (faces; tap several for a shared task), when
 * (one tap, or pick a date) and whether it repeats. A sheet from the bottom on phones,
 * a dialog on computers. `listFor` says where a new task for those people goes.
 */
export function TaskSheet({
  task,
  defaultPeople = [],
  listFor,
  ready = true,
  onClose,
}: {
  /** The task to edit; none to add a new one. */
  task?: Task;
  defaultPeople?: string[];
  listFor?: (people: string[]) => TaskList | undefined;
  /** False while the lists are still loading: adding waits for them. */
  ready?: boolean;
  onClose: () => void;
}) {
  const { activeMembership, can } = useAuth();
  const invalidate = useTaskInvalidation();
  const members = useQuery({
    queryKey: ["members", activeMembership?.tenant_id],
    queryFn: jarvis.listMembers,
  });
  const canAssign = can("tasks.assign");
  const [title, setTitle] = useState(task?.title ?? "");
  const [notes, setNotes] = useState(task?.description ?? "");
  const [people, setPeople] = useState<string[]>(
    task ? task.assignees.map((p) => p.membership_id) : defaultPeople,
  );
  const [due, setDue] = useState(task?.due_at ? localValue(new Date(task.due_at)) : "");
  const [when, setWhen] = useState<string>(task?.due_at ? "pick" : "");
  const [repeat, setRepeat] = useState(task?.recurrence_rule ?? "");
  const everyone = (members.data ?? []).filter((m) => m.status === "active");
  const ordered = [...everyone.filter((m) => m.is_me), ...everyone.filter((m) => !m.is_me)];
  const chosen = ordered.filter((m) => people.includes(m.membership_id));

  const save = useMutation({
    mutationFn: () => {
      const dueAt = due ? new Date(due).toISOString() : null;
      const rule = due && repeat ? repeat : null;
      if (task) {
        return jarvis.updateTask(task.id, {
          title: title.trim(),
          description: notes,
          ...(canAssign ? { assignee_membership_ids: people } : {}),
          due_at: dueAt,
          recurrence_rule: rule,
        });
      }
      return jarvis.createTask({
        list_id: listFor?.(people)?.id,
        title: title.trim(),
        description: notes || undefined,
        assignee_membership_ids: people.length > 0 ? people : undefined,
        due_at: dueAt ?? undefined,
        recurrence_rule: rule ?? undefined,
      });
    },
    onSuccess: () => {
      void invalidate();
      onClose();
    },
  });

  function toggle(id: string) {
    setPeople((now) => (now.includes(id) ? now.filter((p) => p !== id) : [...now, id]));
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (title.trim() && ready) save.mutate();
  }

  const chip = (active: boolean) =>
    `h-9 shrink-0 rounded-full px-3.5 text-sm ${
      active
        ? "bg-indigo-600 font-semibold text-white"
        : "border border-slate-300 bg-white text-slate-700"
    }`;
  const heading = task ? "Edit task" : "New task";
  const action = task
    ? "Save"
    : chosen.length === 1 && !chosen[0]?.is_me
      ? `Add for ${firstName(chosen[0]?.display_name ?? "")}`
      : chosen.length > 1
        ? `Add for ${chosen.length} people`
        : "Add task";

  return (
    <div
      className="fixed inset-0 z-40 flex flex-col justify-end bg-black/40 md:items-center md:justify-center md:p-6"
      onClick={onClose}
    >
      <form
        role="dialog"
        aria-label={heading}
        onSubmit={onSubmit}
        onClick={(e) => e.stopPropagation()}
        className="pb-safe max-h-[90dvh] w-full space-y-4 overflow-y-auto rounded-t-3xl bg-white px-4 pt-3 md:max-w-lg md:rounded-2xl md:p-6"
      >
        <div
          className="mx-auto h-1.5 w-10 rounded-full bg-slate-300 md:hidden"
          aria-hidden="true"
        />
        <div className="flex items-center justify-between">
          <button type="button" className="text-base text-indigo-600" onClick={onClose}>
            Cancel
          </button>
          <h2 className="text-base font-semibold text-slate-900">{heading}</h2>
          {/* Up here too: the phone's keyboard covers the bottom of the sheet. */}
          <button
            type="submit"
            aria-label={`${task ? "Save" : "Add"} (top)`}
            disabled={save.isPending || !title.trim() || !ready}
            className="text-base font-semibold text-indigo-600 disabled:text-slate-400"
          >
            {task ? "Save" : "Add"}
          </button>
        </div>
        <input
          aria-label="What needs doing?"
          className="h-12 w-full rounded-xl border border-slate-300 bg-white px-3 text-[17px] text-slate-900"
          placeholder="What needs doing?"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          enterKeyHint="done"
        />
        {canAssign && (
          <div className="space-y-2">
            <p className="text-xs font-semibold tracking-wide text-slate-500 uppercase">
              For <span className="font-normal normal-case">· tap everyone it's for</span>
            </p>
            <div
              role="group"
              aria-label="For"
              className="-mx-4 flex gap-3 overflow-x-auto px-4 md:mx-0 md:flex-wrap md:px-0"
            >
              {ordered.map((m) => {
                const on = people.includes(m.membership_id);
                return (
                  <button
                    key={m.membership_id}
                    type="button"
                    aria-pressed={on}
                    onClick={() => toggle(m.membership_id)}
                    className="flex w-14 shrink-0 flex-col items-center gap-1"
                  >
                    <span
                      className={`flex h-12 w-12 items-center justify-center rounded-full text-sm font-semibold ${
                        on
                          ? "bg-indigo-600 text-white ring-2 ring-indigo-300"
                          : "bg-slate-100 text-slate-700"
                      }`}
                    >
                      {on ? "✓" : initials(m.display_name)}
                    </span>
                    <span className="w-full truncate text-xs text-slate-700">
                      {m.is_me ? "Me" : firstName(m.display_name)}
                    </span>
                  </button>
                );
              })}
            </div>
            <p className="text-xs text-slate-500">
              {chosen.length === 0
                ? "Not assigned to anyone yet."
                : chosen.length === 1
                  ? `For ${chosen[0]?.is_me ? "you" : (chosen[0]?.display_name ?? "")} · tap another face to share it.`
                  : `For ${chosen.map((m) => (m.is_me ? "you" : firstName(m.display_name))).join(", ")}: any of them can mark it done.`}
            </p>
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
            {due && (
              <button
                type="button"
                className={chip(false)}
                onClick={() => {
                  setWhen("");
                  setDue("");
                }}
              >
                No date
              </button>
            )}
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
              value={REPEATS.some((r) => r.rule === repeat) ? repeat : "custom"}
              onChange={(e) => setRepeat(e.target.value)}
            >
              {REPEATS.map((r) => (
                <option key={r.label} value={r.rule}>
                  {r.label}
                </option>
              ))}
              {!REPEATS.some((r) => r.rule === repeat) && (
                <option value="custom" disabled>
                  {describeRule(repeat) ?? "Custom"}
                </option>
              )}
            </select>
          </label>
        )}
        <textarea
          aria-label="Notes"
          className="min-h-20 w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-base text-slate-900"
          placeholder="Notes (optional)"
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
        />
        <ErrorText error={save.error} />
        <button
          type="submit"
          disabled={save.isPending || !title.trim() || !ready}
          className="mb-3 h-12 w-full rounded-xl bg-indigo-600 text-base font-semibold text-white disabled:bg-indigo-300 md:mb-0"
        >
          {save.isPending ? "Saving…" : action}
        </button>
      </form>
    </div>
  );
}
