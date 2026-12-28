import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Approval } from "../types/api";
import { Button, Card, ErrorText } from "./ui";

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

/** What the children have asked a parent to allow; shown only when there's something. */
export default function ChildRequestsCard() {
  const { activeMembership } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const members = useQuery({ queryKey: ["members", tenantId], queryFn: jarvis.listMembers });
  const approvals = useQuery({ queryKey: ["approvals", tenantId], queryFn: jarvis.listApprovals });
  const pending = (approvals.data ?? []).filter((a) => a.status === "pending");
  if (pending.length === 0) return null;
  const nameOf = (id: string) =>
    members.data?.find((m) => m.membership_id === id)?.display_name ?? "A child";
  return (
    <Card title="Requests from the children">
      <ul className="space-y-2">
        {pending.map((a) => (
          <ApprovalRow key={a.id} approval={a} childName={nameOf(a.requested_by_membership_id)} />
        ))}
      </ul>
    </Card>
  );
}
