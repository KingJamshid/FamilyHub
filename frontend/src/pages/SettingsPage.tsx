import { useQuery } from "@tanstack/react-query";

import AccessTokensCard from "../components/AccessTokens";
import AiSettingsCard from "../components/AiSettings";
import MessagingSettings from "../components/MessagingSettings";
import VoiceSettingsCard from "../components/VoiceSettings";
import { Card, ErrorText, Spinner } from "../components/ui";
import { getCurrentTenant } from "../services/jarvis";
import { useAuth } from "../stores/auth";

function Row({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <div className="flex justify-between py-2 text-sm">
      <dt className="text-slate-500">{label}</dt>
      <dd className="font-medium">{value ?? "-"}</dd>
    </div>
  );
}

export default function SettingsPage() {
  const { me, activeMembership } = useAuth();
  const tenant = useQuery({
    queryKey: ["tenant", activeMembership?.tenant_id],
    queryFn: getCurrentTenant,
  });

  return (
    <div className="grid gap-6 md:grid-cols-2">
      <Card title="Your profile">
        <dl className="divide-y divide-slate-100">
          <Row label="Name" value={me?.user.display_name} />
          <Row label="Email" value={me?.user.email} />
          <Row label="Time zone" value={me?.user.timezone} />
        </dl>
      </Card>
      <Card title="This family / organisation">
        {tenant.isPending && <Spinner />}
        <ErrorText error={tenant.error} />
        {tenant.data && (
          <dl className="divide-y divide-slate-100">
            <Row label="Name" value={tenant.data.name} />
            <Row label="Type" value={tenant.data.tenant_type} />
            <Row label="Assistant name" value={tenant.data.assistant_name} />
            <Row label="Time zone" value={tenant.data.timezone} />
            <Row label="Your role" value={activeMembership?.role_name} />
          </dl>
        )}
      </Card>
      <MessagingSettings />
      <AiSettingsCard />
      <VoiceSettingsCard />
      <AccessTokensCard />
    </div>
  );
}
