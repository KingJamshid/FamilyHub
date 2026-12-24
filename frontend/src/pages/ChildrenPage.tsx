import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { NewTaskForm, TaskListView } from "../components/tasks";
import { Button, Card, ErrorText, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Approval, Member } from "../types/api";

function ApprovalRow({ approval, childName }: { approval: Approval; childName: string }) {
  const queryClient = useQueryClient();
  const decide = useMutation({
    mutationFn: (approve: boolean) => jarvis.decideApproval(approval.id, approve),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["approvals"] }),
  });
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3">
      <div>
        <p className="font-medium">
          {childName} asks: {approval.summary}
        </p>
        <p className="text-xs text-slate-500">
          Expires {new Date(approval.expires_at).toLocaleString()}
        </p>
      </div>
      <div className="flex gap-2">
        <Button disabled={decide.isPending} onClick={() => decide.mutate(true)}>
          Allow
        </Button>
        <Button
          variant="secondary"
          disabled={decide.isPending}
          onClick={() => decide.mutate(false)}
        >
          Decline
        </Button>
      </div>
      <ErrorText error={decide.error} />
    </li>
  );
}

function ChildSection({ child, members }: { child: Member; members: Member[] }) {
  const { activeMembership, can } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const open = useQuery({
    queryKey: ["tasks", "child", tenantId, child.membership_id, "open"],
    queryFn: () => jarvis.listTasks({ assigneeId: child.membership_id }),
  });
  const done = useQuery({
    queryKey: ["tasks", "child", tenantId, child.membership_id, "done"],
    queryFn: () => jarvis.listTasks({ assigneeId: child.membership_id, status: ["completed"] }),
  });
  const review = open.data?.filter((t) => t.status === "needs_review") ?? [];
  const todo = open.data?.filter((t) => t.status !== "needs_review") ?? [];

  return (
    <Card title={child.display_name}>
      <div className="space-y-5">
        <NewTaskForm
          members={members}
          canAssign={can("tasks.assign")}
          defaultAssignee={child.membership_id}
        />
        {open.isPending && <Spinner />}
        <ErrorText error={open.error} />
        {review.length > 0 && (
          <section>
            <h3 className="mb-2 text-sm font-semibold text-amber-700">Waiting for you to check</h3>
            <TaskListView tasks={review} empty="" />
          </section>
        )}
        <section>
          <h3 className="mb-2 text-sm font-semibold text-slate-700">To do</h3>
          <TaskListView tasks={todo} empty={`${child.display_name} is all caught up.`} />
        </section>
        <section>
          <h3 className="mb-2 text-sm font-semibold text-slate-700">Recently done</h3>
          <TaskListView tasks={done.data?.slice(0, 5)} empty="Nothing completed yet." />
        </section>
      </div>
    </Card>
  );
}

export default function ChildrenPage() {
  const { activeMembership, membership } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const members = useQuery({ queryKey: ["members", tenantId], queryFn: jarvis.listMembers });
  const approvals = useQuery({ queryKey: ["approvals", tenantId], queryFn: jarvis.listApprovals });
  const guarded = new Set(membership?.guardian_of ?? []);
  const children = (members.data ?? []).filter((m) => guarded.has(m.membership_id));
  const pending = (approvals.data ?? []).filter((a) => a.status === "pending");
  const nameOf = (id: string) =>
    members.data?.find((m) => m.membership_id === id)?.display_name ?? "A child";

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">Children</h1>
      {pending.length > 0 && (
        <Card title="Requests">
          <ul className="space-y-2">
            {pending.map((a) => (
              <ApprovalRow
                key={a.id}
                approval={a}
                childName={nameOf(a.requested_by_membership_id)}
              />
            ))}
          </ul>
        </Card>
      )}
      {members.isPending && <Spinner />}
      {!members.isPending && children.length === 0 && (
        <p className="text-slate-500">
          You aren't a guardian of any children here yet. Add a child from the Members page.
        </p>
      )}
      {children.map((child) => (
        <ChildSection key={child.membership_id} child={child} members={members.data ?? []} />
      ))}
    </div>
  );
}
