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
