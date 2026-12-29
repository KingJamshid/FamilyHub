import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { TaskListView, TaskSheet } from "../components/tasks";
import { Card, ErrorText, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Task, TaskList } from "../types/api";

const MINE = "__mine";
const EVERYONE = "__everyone"; // a screen in the house: every family task it can see
const PERSON = "person:"; // a family member's tasks, across every list
const CLOSED: Task["status"][] = ["completed", "cancelled", "archived"];

/** Finished tasks, most recently finished first, folded away until asked for. */
function DoneSection({ tasks, showList }: { tasks: Task[]; showList: boolean }) {
  const [open, setOpen] = useState(false);
  if (tasks.length === 0) return null;
  const recent = [...tasks].sort((a, b) =>
    (b.completed_at ?? "").localeCompare(a.completed_at ?? ""),
  );
  return (
    <div className="border-t border-slate-100 pt-3">
      <button
        type="button"
        className="text-sm font-medium text-slate-600 hover:underline"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        {open ? "Hide done" : `Show done (${tasks.length})`}
      </button>
      {open && (
        <div className="mt-3">
          <TaskListView tasks={recent} showList={showList} empty="" />
        </div>
      )}
    </div>
  );
}

function groupLists(lists: TaskList[], myMembershipId: string | undefined) {
  return {
    mine: lists.filter((l) => l.owner_membership_id === myMembershipId),
    shared: lists.filter(
      (l) => l.visibility === "family_shared" || l.visibility === "shared_with_users",
    ),
  };
}

function ListButton({
  label,
  active,
  onSelect,
}: {
  label: string;
  active: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      aria-pressed={active}
      className={`h-9 shrink-0 rounded-full px-3.5 text-sm md:block md:h-auto md:w-full md:rounded-md md:px-3 md:py-1.5 md:text-left ${
        active
          ? "bg-slate-900 font-semibold text-white md:bg-indigo-50 md:font-medium md:text-indigo-700"
          : "border border-slate-300 bg-white md:border-0 md:bg-transparent md:hover:bg-slate-100"
      }`}
      onClick={onSelect}
    >
      {label}
    </button>
  );
}

/** Tasks in any of these views, once each. */
function merged(groups: Task[][]): Task[] {
  const seen = new Map<string, Task>();
  for (const task of groups.flat()) seen.set(task.id, task);
  return [...seen.values()].sort((a, b) => (a.due_at ?? "9999").localeCompare(b.due_at ?? "9999"));
}

/**
 * Tasks: Mine (for me, or in my own lists), each family member's (parents), and the
 * shared lists. One "Add a task" button opens the task sheet; each task can be edited.
 */
export default function TasksPage() {
  const { activeMembership, membership, can } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const me = membership?.membership_id;
  // The Kitchen has no tasks of its own: it shows everyone's.
  const isScreen = Boolean(membership?.is_screen);
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<string>(isScreen ? EVERYONE : MINE);
  const [adding, setAdding] = useState(false);

  // Create the personal and family lists on first visit (idempotent on the server).
  const defaults = useMutation({
    mutationFn: jarvis.ensureDefaultLists,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["tasks", "lists"] }),
  });
  const { mutate: ensureDefaults } = defaults;
  useEffect(() => {
    ensureDefaults();
  }, [ensureDefaults, tenantId]);

  const lists = useQuery({ queryKey: ["tasks", "lists", tenantId], queryFn: jarvis.listTaskLists });
  const members = useQuery({ queryKey: ["members", tenantId], queryFn: jarvis.listMembers });
  const groups = groupLists(lists.data ?? [], me);
  const myLists = groups.mine.map((l) => l.id);
  const selectedList = lists.data?.find((l) => l.id === selected);
  const personId = selected.startsWith(PERSON) ? selected.slice(PERSON.length) : null;
  const person = members.data?.find((m) => m.membership_id === personId);
  const tasks = useQuery({
    queryKey: ["tasks", "items", tenantId, selected, myLists.join(",")],
    queryFn: async () =>
      selected === EVERYONE
        ? jarvis.listTasks({ includeClosed: true })
        : selected === MINE
          ? merged(
              await Promise.all([
                jarvis.listTasks({ assigneeId: me, includeClosed: true }),
                ...myLists.map((id) => jarvis.listTasks({ listId: id, includeClosed: true })),
              ]),
            )
          : personId
            ? jarvis.listTasks({ assigneeId: personId, includeClosed: true })
            : jarvis.listTasks({ listId: selected, includeClosed: true }),
    enabled: Boolean(membership),
  });

  const open = (tasks.data ?? []).filter((t) => !CLOSED.includes(t.status));
  const done = (tasks.data ?? []).filter((t) => CLOSED.includes(t.status));
  const canAssign = can("tasks.assign");
  // Parents see each family member's tasks (a child's go in the child's own list).
  const people = canAssign
    ? (members.data ?? []).filter((m) => !m.is_me && m.status === "active")
    : [];
  const familyList = groups.shared.find((l) => l.can_write);
  const showList = selected === MINE || selected === EVERYONE || Boolean(personId);
  // The sheet waits for the default lists before adding, so a task always has a list.
  const listsReady = defaults.isSuccess && Boolean(lists.data) && !lists.isFetching;
  const canAdd = !selectedList || selectedList.can_write;

  /** Where a new task goes: the open list; a lone child's own list; my own list for me
   * alone (or no one); otherwise the family list everyone on it can see. */
  function listFor(chosen: string[]) {
    if (selectedList) return selectedList;
    const who = (members.data ?? []).filter((m) => chosen.includes(m.membership_id));
    if (who.length === 1 && who[0]?.is_child) return undefined;
    if (isScreen) return familyList; // the Kitchen keeps nothing of its own
    if (who.every((m) => m.is_me)) return groups.mine[0] ?? familyList;
    return familyList;
  }

  const title = selectedList
    ? selectedList.name
    : person
      ? `${person.display_name}'s tasks`
      : selected === EVERYONE
        ? "Everyone"
        : "Mine";

  return (
    <div className="grid gap-4 md:grid-cols-[220px_1fr] md:gap-6">
      <nav
        aria-label="Task lists"
        className="-mx-4 flex gap-2 overflow-x-auto px-4 [scrollbar-width:none] md:mx-0 md:block md:space-y-4 md:px-0"
      >
        <div className="contents md:block">
          {isScreen ? (
            <ListButton
              label="Everyone"
              active={selected === EVERYONE}
              onSelect={() => setSelected(EVERYONE)}
            />
          ) : (
            <ListButton
              label="Mine"
              active={selected === MINE}
              onSelect={() => setSelected(MINE)}
            />
          )}
        </div>
        {people.length > 0 && (
          <div className="contents md:block">
            <p className="hidden px-3 text-xs font-semibold uppercase text-slate-400 md:block">
              People
            </p>
            {people.map((m) => (
              <ListButton
                key={m.membership_id}
                label={m.display_name.split(" ")[0] ?? m.display_name}
                active={selected === PERSON + m.membership_id}
                onSelect={() => setSelected(PERSON + m.membership_id)}
              />
            ))}
          </div>
        )}
        {groups.shared.length > 0 && (
          <div className="contents md:block">
            <p className="hidden px-3 text-xs font-semibold uppercase text-slate-400 md:block">
              Shared lists
            </p>
            {groups.shared.map((l) => (
              <ListButton
                key={l.id}
                label={l.name}
                active={selected === l.id}
                onSelect={() => setSelected(l.id)}
              />
            ))}
          </div>
        )}
      </nav>

      <Card title={title}>
        <div className="space-y-4">
          {canAdd && (
            // Phones: a round + above the tab bar. Computers: a labelled button.
            <button
              type="button"
              onClick={() => setAdding(true)}
              className="fixed right-4 bottom-[calc(env(safe-area-inset-bottom)+4.75rem)] z-30 flex h-14 w-14 items-center justify-center gap-2 rounded-full bg-indigo-600 font-semibold text-white shadow-lg hover:bg-indigo-700 md:static md:h-10 md:w-auto md:rounded-xl md:px-4 md:text-sm md:shadow-none"
            >
              <svg
                width="22"
                height="22"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.5"
                strokeLinecap="round"
                aria-hidden="true"
              >
                <path d="M12 5v14M5 12h14" />
              </svg>
              <span className="sr-only md:not-sr-only">
                {person ? `Add a task for ${person.display_name.split(" ")[0]}` : "Add a task"}
              </span>
            </button>
          )}
          {selectedList && !selectedList.can_write && (
            <p className="text-sm text-slate-500">You can view this list but not add to it.</p>
          )}
          {tasks.isPending && <Spinner />}
          <ErrorText error={tasks.error ?? lists.error ?? defaults.error} />
          <TaskListView
            tasks={tasks.data && open}
            showList={showList}
            empty={
              selected === MINE
                ? "Nothing for you right now."
                : selected === EVERYONE
                  ? "Nobody has anything to do right now."
                  : person
                    ? `${person.display_name} is all caught up.`
                    : "No tasks yet."
            }
          />
          <DoneSection key={`done:${selected}`} tasks={done} showList={showList} />
        </div>
      </Card>

      {adding && (
        <TaskSheet
          defaultPeople={
            person
              ? [person.membership_id]
              : selected === MINE && canAssign && me && !isScreen
                ? [me]
                : []
          }
          listFor={listFor}
          ready={listsReady}
          onClose={() => setAdding(false)}
        />
      )}
    </div>
  );
}
