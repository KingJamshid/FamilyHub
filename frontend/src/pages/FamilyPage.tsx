import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import PairingPanel from "../components/PairingPanel";
import { Button, Card, ErrorText, Field, Select, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { Member, Role } from "../types/api";

// The server enforces every rule below; the UI only avoids offering actions that would fail.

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
    mutationFn: (roleId: string) => jarvis.changeMemberRole(member.membership_id, roleId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["members"] }),
  });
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

function ChildTools({ child }: { child: Member }) {
  const queryClient = useQueryClient();
  const [showDevices, setShowDevices] = useState(false);
  const [pin, setPin] = useState("");
  const devices = useQuery({
    queryKey: ["devices", child.membership_id],
    queryFn: () => jarvis.listDevices(child.membership_id),
    enabled: showDevices,
  });
  const revoke = useMutation({
    mutationFn: (sessionId: string) => jarvis.revokeDevice(child.membership_id, sessionId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["devices", child.membership_id] }),
  });
  const savePin = useMutation({
    mutationFn: () => jarvis.setChildPin(child.membership_id, pin),
    onSuccess: () => setPin(""),
  });

  return (
    <div className="mt-3 space-y-3 rounded-lg bg-slate-50 p-3">
      <PairingPanel childId={child.membership_id} childName={child.display_name} />
      <div className="flex flex-wrap items-end gap-2">
        <form
          className="flex items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            savePin.mutate();
          }}
        >
          <Field
            id={`pin-${child.membership_id}`}
            label="New PIN (4–8 digits)"
            inputMode="numeric"
            pattern="\d{4,8}"
            value={pin}
            onChange={(e) => setPin(e.target.value)}
          />
          <Button
            variant="secondary"
            type="submit"
            disabled={!/^\d{4,8}$/.test(pin) || savePin.isPending}
          >
            Set PIN
          </Button>
        </form>
        <Button variant="secondary" onClick={() => setShowDevices((v) => !v)}>
          {showDevices ? "Hide devices" : "Devices"}
        </Button>
      </div>
      {savePin.isSuccess && <p className="text-sm text-emerald-700">PIN updated.</p>}
      <ErrorText error={savePin.error ?? revoke.error} />
      {showDevices && (
        <ul className="space-y-1 text-sm">
          {devices.data?.length === 0 && <li className="text-slate-500">No signed-in devices.</li>}
          {devices.data?.map((d) => (
            <li key={d.session_id} className="flex items-center justify-between">
              <span>
                {d.device_name}{" "}
                <span className="text-slate-400">
                  · last used {new Date(d.last_seen_at).toLocaleDateString()}
                </span>
              </span>
              <button
                className="text-red-600 hover:underline"
                onClick={() => revoke.mutate(d.session_id)}
              >
                Sign out
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function AddChild() {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => jarvis.createChild(name),
    onSuccess: async () => {
      setName("");
      // Guardian links changed: refresh members and my membership (guardian_of).
      await queryClient.invalidateQueries({ queryKey: ["members"] });
    },
  });
  const { reload } = useAuth();

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    create.mutate(undefined, { onSuccess: () => void reload() });
  }

  return (
    <form className="space-y-3" onSubmit={onSubmit}>
      <Field
        id="child_name"
        label="Child's name"
        value={name}
        onChange={(e) => setName(e.target.value)}
        required
      />
      <ErrorText error={create.error} />
      {create.data && (
        <p className="text-sm text-emerald-700">
          {create.data.display_name} added (username <b>{create.data.username}</b>). Use “Set up
          device” below to sign them in.
        </p>
      )}
      <Button type="submit" disabled={create.isPending}>
        Add child
      </Button>
    </form>
  );
}

function InviteAdult({ roles }: { roles: Role[] }) {
  const queryClient = useQueryClient();
  const { membership } = useAuth();
  const assignable = roles.filter((r) => !r.is_child && (!r.is_owner || membership?.is_owner));
  const [email, setEmail] = useState("");
  const [roleId, setRoleId] = useState("");
  const [copied, setCopied] = useState(false);
  const invite = useMutation({
    mutationFn: () =>
      jarvis.createInvitation(
        email,
        roleId || (assignable.find((r) => r.key === "adult_member") ?? assignable[0])?.id || "",
      ),
    onSuccess: () => {
      setEmail("");
      setCopied(false);
      void queryClient.invalidateQueries({ queryKey: ["invitations"] });
    },
  });

  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        invite.mutate();
      }}
    >
      <Field
        id="invite_email"
        label="Email"
        type="email"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        required
      />
      <Select
        id="invite_role"
        label="Role"
        value={roleId}
        onChange={(e) => setRoleId(e.target.value)}
      >
        <option value="">Adult member</option>
        {assignable
          .filter((r) => r.key !== "adult_member")
          .map((r) => (
            <option key={r.id} value={r.id}>
              {r.display_name}
            </option>
          ))}
      </Select>
      <ErrorText error={invite.error} />
      {invite.data && (
        <div className="space-y-2 rounded-lg bg-emerald-50 p-3 text-sm">
          <p>Send this link to them (it works once, for that email, for 7 days):</p>
          <code className="block break-all rounded bg-white p-2 text-xs">
            {invite.data.invite_url}
          </code>
          <Button
            type="button"
            variant="secondary"
            onClick={() =>
              void navigator.clipboard.writeText(invite.data.invite_url).then(() => setCopied(true))
            }
          >
            {copied ? "Copied" : "Copy link"}
          </Button>
        </div>
      )}
      <Button type="submit" disabled={invite.isPending}>
        Create invitation
      </Button>
    </form>
  );
}

function PendingInvitations() {
  const { activeMembership } = useAuth();
  const queryClient = useQueryClient();
  const invitations = useQuery({
    queryKey: ["invitations", activeMembership?.tenant_id],
    queryFn: jarvis.listInvitations,
  });
  const revoke = useMutation({
    mutationFn: jarvis.revokeInvitation,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["invitations"] }),
  });
  if (!invitations.data?.length) return null;
  return (
    <Card title="Pending invitations">
      <ul className="divide-y divide-slate-100 text-sm">
        {invitations.data.map((i) => (
          <li key={i.id} className="flex items-center justify-between py-2">
            <span>
              {i.email}{" "}
              <span className="text-slate-400">
                · expires {new Date(i.expires_at).toLocaleDateString()}
              </span>
            </span>
            <button className="text-red-600 hover:underline" onClick={() => revoke.mutate(i.id)}>
              Cancel
            </button>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export default function FamilyPage() {
  const { activeMembership, membership, can } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const members = useQuery({ queryKey: ["members", tenantId], queryFn: jarvis.listMembers });
  const roles = useQuery({ queryKey: ["roles", tenantId], queryFn: jarvis.listRoles });
  const canManage = Boolean(membership?.is_owner) || can("users.manage");
  const guarded = new Set(membership?.guardian_of ?? []);
  const isFamily = activeMembership?.tenant_type === "family";

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">{activeMembership?.tenant_name}</h1>
      <Card title="Members">
        {members.isPending && <Spinner />}
        <ErrorText error={members.error} />
        <ul className="divide-y divide-slate-100">
          {members.data?.map((m) => (
            <li key={m.membership_id} className="py-3">
              <div className="flex items-center justify-between">
                <div>
                  <p className="font-medium">
                    {m.display_name}{" "}
                    {m.is_me && <span className="text-sm text-slate-400">(you)</span>}
                  </p>
                  {m.email && <p className="text-sm text-slate-500">{m.email}</p>}
                </div>
                <RoleControl member={m} roles={roles.data ?? []} canManage={canManage} />
              </div>
              {m.is_child && guarded.has(m.membership_id) && <ChildTools child={m} />}
            </li>
          ))}
        </ul>
      </Card>

      <div className="grid gap-6 md:grid-cols-2">
        {isFamily && can("children.manage") && (
          <Card title="Add a child">
            <AddChild />
          </Card>
        )}
        {can("users.manage") && (
          <Card title="Invite an adult">
            <InviteAdult roles={roles.data ?? []} />
          </Card>
        )}
      </div>
      {(can("users.manage") || can("children.manage")) && <PendingInvitations />}
    </div>
  );
}
