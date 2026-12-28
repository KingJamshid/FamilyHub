import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { NewTaskForm, TaskListView } from "../components/tasks";
import { Card, ErrorText, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Task, TaskList } from "../types/api";

const ASSIGNED = "__assigned";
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
    children: lists.filter(
      (l) => l.visibility === "guardians" && l.owner_membership_id !== myMembershipId,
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
      className={`block w-full rounded-md px-3 py-1.5 text-left text-sm ${
        active ? "bg-indigo-50 font-medium text-indigo-700" : "hover:bg-slate-100"
      }`}
      onClick={onSelect}
    >
      {label}
    </button>
  );
}

export default function TasksPage() {
  const { activeMembership, membership, can } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<string>(ASSIGNED);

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
  const selectedList = lists.data?.find((l) => l.id === selected);
  const personId = selected.startsWith(PERSON) ? selected.slice(PERSON.length) : null;
  const person = members.data?.find((m) => m.membership_id === personId);
  const tasks = useQuery({
    queryKey: ["tasks", "items", tenantId, selected],
    queryFn: () =>
      selected === ASSIGNED
        ? jarvis.listTasks({ assigneeId: membership?.membership_id, includeClosed: true })
        : personId
          ? jarvis.listTasks({ assigneeId: personId, includeClosed: true })
          : jarvis.listTasks({ listId: selected, includeClosed: true }),
    enabled: Boolean(membership),
  });

  const groups = groupLists(lists.data ?? [], membership?.membership_id);
  const open = (tasks.data ?? []).filter((t) => !CLOSED.includes(t.status));
  const done = (tasks.data ?? []).filter((t) => CLOSED.includes(t.status));
  const canAssign = can("tasks.assign");
  // Parents see each family member's tasks (a child's go in the child's own list).
  const people = canAssign
    ? (members.data ?? []).filter((m) => !m.is_me && m.status === "active")
    : [];
  const familyList = groups.shared.find((l) => l.can_write);
  const showList = selected === ASSIGNED || Boolean(personId);

  return (
    <div className="grid gap-6 md:grid-cols-[220px_1fr]">
      <nav aria-label="Task lists" className="space-y-4">
        <div>
          <ListButton
            label="Assigned to me"
            active={selected === ASSIGNED}
            onSelect={() => setSelected(ASSIGNED)}
          />
        </div>
        {people.length > 0 && (
          <div>
            <p className="px-3 text-xs font-semibold uppercase text-slate-400">People</p>
            {people.map((m) => (
              <ListButton
                key={m.membership_id}
                label={m.display_name}
                active={selected === PERSON + m.membership_id}
                onSelect={() => setSelected(PERSON + m.membership_id)}
              />
            ))}
          </div>
        )}
        {groups.mine.length > 0 && (
          <div>
            <p className="px-3 text-xs font-semibold uppercase text-slate-400">Mine</p>
            {groups.mine.map((l) => (
              <ListButton
                key={l.id}
                label={l.name}
                active={selected === l.id}
                onSelect={() => setSelected(l.id)}
              />
            ))}
          </div>
        )}
        {groups.shared.length > 0 && (
          <div>
            <p className="px-3 text-xs font-semibold uppercase text-slate-400">Shared</p>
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
        {groups.children.length > 0 && (
          <div>
            <p className="px-3 text-xs font-semibold uppercase text-slate-400">Children</p>
            {groups.children.map((l) => (
              <ListButton
                key={l.id}
                label={`${l.owner_name ?? ""}: ${l.name}`}
                active={selected === l.id}
                onSelect={() => setSelected(l.id)}
              />
            ))}
          </div>
        )}
      </nav>

      <Card
        title={
          selectedList
            ? selectedList.name
            : person
              ? `${person.display_name}'s tasks`
              : "Assigned to me"
        }
      >
        <div className="space-y-4">
          {person && (
            <NewTaskForm
              key={`person-form:${person.membership_id}`}
              list={person.is_child ? undefined : familyList}
              members={members.data ?? []}
              canAssign={canAssign}
              defaultAssignee={person.membership_id}
            />
          )}
          {selectedList?.can_write && (
            <NewTaskForm
              key={`list-form:${selectedList.id}`}
              list={selectedList}
              members={members.data ?? []}
              canAssign={canAssign}
              defaultAssignee={
                selectedList.visibility === "guardians"
                  ? (selectedList.owner_membership_id ?? undefined)
                  : undefined
              }
            />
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
              selected === ASSIGNED
                ? "Nothing assigned to you right now."
                : person
                  ? `${person.display_name} is all caught up.`
                  : "No tasks yet."
            }
          />
          <DoneSection key={`done:${selected}`} tasks={done} showList={showList} />
        </div>
      </Card>
    </div>
  );
}
