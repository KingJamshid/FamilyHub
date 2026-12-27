import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as jarvis from "../services/jarvis";
import type { CloudPolicy } from "../types/api";
import { Card, ErrorText } from "./ui";

const OPTIONS: { value: CloudPolicy; label: string; detail: string }[] = [
  {
    value: "off",
    label: "Off",
    detail: "Everything is answered by the AI on this computer.",
  },
  {
    value: "general",
    label: "General questions only",
    detail:
      "Questions that don't involve the family's memories, documents, calendars or email may use the cloud model. Anything with family data stays here.",
  },
  {
    value: "all",
    label: "Everything",
    detail:
      "The cloud model may see the family's information when it helps answer. Faster and smarter, but the data leaves this computer.",
  },
];

export default function AiSettingsCard() {
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: ["ai-settings"], queryFn: jarvis.getAiSettings });
  const save = useMutation({
    mutationFn: jarvis.setAiSettings,
    onSuccess: (data) => queryClient.setQueryData(["ai-settings"], data),
  });
  const data = settings.data;
  if (!data) return <ErrorText error={settings.error} />;

  return (
    <Card title="AI and privacy">
      {!data.cloud_available ? (
        <p className="text-sm text-slate-600">
          All answers come from the AI running on this computer. No cloud AI is set up on this
          Jarvis.
        </p>
      ) : (
        <fieldset className="space-y-3" disabled={!data.can_change || save.isPending}>
          <legend className="mb-2 text-sm text-slate-600">
            A cloud model ({data.cloud_model}) is available. Choose when the family may use it.
            {!data.can_change && " Only the owner can change this."}
          </legend>
          {OPTIONS.map((o) => (
            <label key={o.value} className="flex gap-2 text-sm">
              <input
                type="radio"
                name="cloud-ai"
                value={o.value}
                checked={data.cloud_ai === o.value}
                onChange={() => save.mutate(o.value)}
              />
              <span>
                <span className="font-medium">{o.label}</span>
                <span className="block text-xs text-slate-500">{o.detail}</span>
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <ErrorText error={save.error} />
    </Card>
  );
}
