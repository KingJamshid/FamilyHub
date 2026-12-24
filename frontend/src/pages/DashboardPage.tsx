import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";

import { Card, ErrorText, Spinner } from "../components/ui";
import { listMembers, listVaults } from "../services/jarvis";
import { useAuth } from "../stores/auth";

function greeting(date = new Date()): string {
  const hour = date.getHours();
  if (hour < 12) return "Good morning";
  if (hour < 18) return "Good afternoon";
  return "Good evening";
}

export default function DashboardPage() {
  const { me, activeMembership } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  // Query keys always include the tenant so cached data can never cross tenants.
  const members = useQuery({ queryKey: ["members", tenantId], queryFn: listMembers });
  const vaults = useQuery({ queryKey: ["vaults", tenantId], queryFn: listVaults });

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

      <div className="grid gap-6 md:grid-cols-2">
        <Card title="Members">
          {members.isPending && <Spinner />}
          <ErrorText error={members.error} />
          {members.data && (
            <>
              <p className="text-3xl font-semibold">{members.data.length}</p>
              <Link className="text-sm text-indigo-600 hover:underline" to="/family">
                View members
              </Link>
            </>
          )}
        </Card>

        <Card title="Vaults you can see">
          {vaults.isPending && <Spinner />}
          <ErrorText error={vaults.error} />
          <ul className="space-y-2">
            {vaults.data?.map((v) => (
              <li key={v.id} className="flex items-center justify-between text-sm">
                <span>
                  {v.is_mine ? "My vault" : v.vault_type === "tenant" ? `${v.name} vault` : v.name}
                </span>
                <span className="text-slate-400">{v.can_write ? "read & write" : "read only"}</span>
              </li>
            ))}
          </ul>
        </Card>
      </div>

      <Card title="Coming next">
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600">
          <li>Invite your partner and create children's accounts (Phase 2)</li>
          <li>Task lists and chores (Phase 2)</li>
          <li>Ask Jarvis: chat and memory (Phase 3)</li>
        </ul>
      </Card>
    </div>
  );
}
