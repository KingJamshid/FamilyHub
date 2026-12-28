import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";

import ChildRequestsCard from "../components/ChildRequests";
import RemindersCard from "../components/Reminders";
import { TaskListView } from "../components/tasks";
import { Card, ErrorText, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";

function greeting(date = new Date()): string {
  const hour = date.getHours();
  if (hour < 12) return "Good morning";
  if (hour < 18) return "Good afternoon";
  return "Good evening";
}

function ChildDashboard() {
  const { me, activeMembership, membership } = useAuth();
  const mine = useQuery({
    queryKey: ["tasks", "dashboard", activeMembership?.tenant_id, "mine"],
    queryFn: () => jarvis.listTasks({ assigneeId: membership?.membership_id }),
    enabled: Boolean(membership),
  });

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <h1 className="text-3xl font-semibold">
        {greeting()}, {me?.user.display_name}! 👋
      </h1>
      <Card title="My jobs">
        {mine.isPending && <Spinner />}
        <ErrorText error={mine.error} />
        <TaskListView tasks={mine.data} showList empty="Nothing to do right now. Nice work! 🎉" />
      </Card>
      <RemindersCard />
      <p className="text-center text-sm text-slate-500">
        <Link className="text-indigo-600 hover:underline" to="/tasks">
          See all my lists
        </Link>
      </p>
    </div>
  );
}

function AdultDashboard() {
  const { me, activeMembership, membership } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const isGuardian = (membership?.guardian_of.length ?? 0) > 0;
  const mine = useQuery({
    queryKey: ["tasks", "dashboard", tenantId, "mine"],
    queryFn: () => jarvis.listTasks({ assigneeId: membership?.membership_id }),
    enabled: Boolean(membership),
  });
  const toReview = useQuery({
    queryKey: ["tasks", "dashboard", tenantId, "review"],
    queryFn: () => jarvis.listTasks({ status: ["needs_review"] }),
    enabled: isGuardian,
  });
  const reviewable = toReview.data?.filter((t) => t.can_review) ?? [];
  const vaults = useQuery({ queryKey: ["vaults", tenantId], queryFn: jarvis.listVaults });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">
          {greeting()}, {me?.user.display_name}.
        </h1>
        <p className="text-slate-500">
          {activeMembership?.tenant_name} · {activeMembership?.role_name}
        </p>
      </div>

      <ChildRequestsCard />
      {reviewable.length > 0 && (
        <Card title="Waiting for you to check">
          <TaskListView tasks={reviewable} showList empty="" />
        </Card>
      )}

      <div className="grid gap-6 md:grid-cols-2">
        <Card title="Assigned to me">
          {mine.isPending && <Spinner />}
          <ErrorText error={mine.error} />
          <TaskListView tasks={mine.data?.slice(0, 6)} showList empty="Nothing assigned to you." />
          <Link className="mt-3 inline-block text-sm text-indigo-600 hover:underline" to="/tasks">
            All tasks
          </Link>
        </Card>
        <RemindersCard />
        <Card title="Vaults">
          <ul className="space-y-2">
            {vaults.data?.map((v) => (
              <li key={v.id} className="flex items-center justify-between text-sm">
                <span>
                  {v.is_mine
                    ? "My vault"
                    : v.vault_type === "tenant"
                      ? `${v.name} vault`
                      : (v.owner_name ?? v.name)}
                </span>
                <span className="text-slate-400">{v.can_write ? "read & write" : "read only"}</span>
              </li>
            ))}
          </ul>
          <Link
            className="mt-3 inline-block text-sm text-indigo-600 hover:underline"
            to="/knowledge?section=vaults"
          >
            Open vaults
          </Link>
        </Card>
      </div>
    </div>
  );
}

export default function DashboardPage() {
  const { membership } = useAuth();
  return membership?.is_child ? <ChildDashboard /> : <AdultDashboard />;
}
