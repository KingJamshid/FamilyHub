import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";

import AccessTokensCard from "../components/AccessTokens";
import AiSettingsCard from "../components/AiSettings";
import AppearanceChoice from "../components/Appearance";
import McpServersCard from "../components/McpServers";
import ScreensCard from "../components/Screens";
import { FamilyTimeZone, MyTimeZone } from "../components/TimeZone";
import MessagingSettings from "../components/MessagingSettings";
import VoiceSettingsCard from "../components/VoiceSettings";
import { Card, ErrorText, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import MembersSection from "./FamilyPage";
import ConnectionsSection from "./IntegrationsPage";

const SECTIONS = [
  { key: "family", label: "Family" },
  { key: "connections", label: "Connections" },
  { key: "assistant", label: "Assistant" },
  { key: "advanced", label: "Advanced" },
] as const;
type Section = (typeof SECTIONS)[number]["key"];

function Row({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <div className="flex justify-between py-2 text-sm">
      <dt className="text-slate-500">{label}</dt>
      <dd className="font-medium">{value ?? "-"}</dd>
    </div>
  );
}

function FamilySection() {
  const { me, activeMembership, membership, can } = useAuth();
  const tenant = useQuery({
    queryKey: ["tenant", activeMembership?.tenant_id],
    queryFn: jarvis.getCurrentTenant,
  });
  return (
    <div className="space-y-6">
      <div className="grid gap-6 md:grid-cols-2">
        <Card title="Your profile">
          <dl className="divide-y divide-slate-100">
            <Row label="Name" value={me?.user.display_name} />
            <Row label="Email" value={me?.user.email} />
            {me && <MyTimeZone current={me.user.timezone} />}
          </dl>
          <div className="mt-4 border-t border-slate-100 pt-4">
            <AppearanceChoice />
          </div>
        </Card>
        <Card title="This family / organisation">
          {tenant.isPending && <Spinner />}
          <ErrorText error={tenant.error} />
          {tenant.data && (
            <dl className="divide-y divide-slate-100">
              <Row label="Name" value={tenant.data.name} />
              <Row label="Type" value={tenant.data.tenant_type} />
              <Row label="Assistant name" value={tenant.data.assistant_name} />
              {can("tenant.manage") ? (
                <FamilyTimeZone current={tenant.data.timezone} />
              ) : (
                <Row label="Time zone" value={tenant.data.timezone} />
              )}
              <Row label="Your role" value={activeMembership?.role_name} />
            </dl>
          )}
        </Card>
      </div>
      <MembersSection />
      {!membership?.is_child && <ScreensCard />}
    </div>
  );
}

function AssistantSection() {
  return (
    <div className="grid gap-6 md:grid-cols-2">
      <AiSettingsCard />
      <VoiceSettingsCard />
      <MessagingSettings />
    </div>
  );
}

function AdvancedSection() {
  const available = useQuery({
    queryKey: ["integrations", "available"],
    queryFn: jarvis.integrationAvailability,
  });
  return (
    <div className="space-y-6">
      {available.data?.encryption && <McpServersCard />}
      <AccessTokensCard />
    </div>
  );
}

export default function SettingsPage() {
  const [params, setParams] = useSearchParams();
  const wanted = params.get("section");
  const section: Section = SECTIONS.some((s) => s.key === wanted) ? (wanted as Section) : "family";

  function choose(key: Section) {
    setParams({ section: key }, { replace: true });
  }

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold text-slate-900">Settings</h1>
      <div className="flex flex-wrap gap-2" role="tablist" aria-label="Settings sections">
        {SECTIONS.map((s) => (
          <button
            key={s.key}
            role="tab"
            aria-selected={section === s.key}
            onClick={() => choose(s.key)}
            className={`rounded-full px-4 py-1.5 text-sm ${
              section === s.key
                ? "bg-slate-900 text-white"
                : "bg-slate-100 text-slate-700 hover:bg-slate-200"
            }`}
          >
            {s.label}
          </button>
        ))}
      </div>
      {section === "family" && <FamilySection />}
      {section === "connections" && <ConnectionsSection />}
      {section === "assistant" && <AssistantSection />}
      {section === "advanced" && <AdvancedSection />}
    </div>
  );
}
