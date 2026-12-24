import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { Card, ErrorText, Spinner } from "../components/ui";
import { changeMemberRole, listMembers, listRoles } from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Member, Role } from "../types/api";

function RoleControl({
  member,
  roles,
  canManage,
}: {
  member: Member;
  roles: Role[];
  canManage: boolean;
}) {
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: (roleId: string) => changeMemberRole(member.membership_id, roleId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["members"] }),
  });

  // The server enforces every rule; this only avoids offering controls that would fail.
  if (!canManage || member.is_me) {
    return <span className="text-sm text-slate-600">{member.role_name}</span>;
  }
  return (
    <div className="text-right">
      <select
        aria-label={`Role for ${member.display_name}`}
        className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm"
        value={member.role_id}
        disabled={mutation.isPending}
        onChange={(e) => mutation.mutate(e.target.value)}
      >
        {roles.map((r) => (
          <option key={r.id} value={r.id}>
            {r.display_name}
          </option>
        ))}
      </select>
      <ErrorText error={mutation.error} />
    </div>
  );
}

export default function FamilyPage() {
  const { activeMembership } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const members = useQuery({ queryKey: ["members", tenantId], queryFn: listMembers });
  const roles = useQuery({ queryKey: ["roles", tenantId], queryFn: listRoles });
  const me = members.data?.find((m) => m.is_me);
  const canManage = Boolean(me?.is_owner);

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">{activeMembership?.tenant_name}</h1>
      <Card title="Members">
        {members.isPending && <Spinner />}
        <ErrorText error={members.error} />
        <ul className="divide-y divide-slate-100">
          {members.data?.map((m) => (
            <li key={m.membership_id} className="flex items-center justify-between py-3">
              <div>
                <p className="font-medium">
                  {m.display_name}{" "}
                  {m.is_me && <span className="text-sm text-slate-400">(you)</span>}
                </p>
                {m.email && <p className="text-sm text-slate-500">{m.email}</p>}
              </div>
              <RoleControl member={m} roles={roles.data ?? []} canManage={canManage} />
            </li>
          ))}
        </ul>
        <p className="mt-4 text-sm text-slate-500">
          Inviting adults and creating children's accounts arrives in Phase 2.
        </p>
      </Card>
    </div>
  );
}
