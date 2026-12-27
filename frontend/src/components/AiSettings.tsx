import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { AiSettings, CloudPolicy } from "../types/api";
import { Button, Card, ErrorText, Field, Select } from "./ui";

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

/** The family's own cloud AI key (one provider at a time) and model. Owners and admins only. */
function KeyForm({ data, onSaved }: { data: AiSettings; onSaved: () => void }) {
  const [providerId, setProviderId] = useState(data.provider ?? data.providers[0]?.id ?? "");
  const provider = data.providers.find((p) => p.id === providerId);
  const models = provider?.models ?? [];
  const [model, setModel] = useState(data.model ?? models[0]?.id ?? "");
  const [apiKey, setApiKey] = useState("");
  // The current key is kept only when staying with the same provider.
  const keepsKey = data.key_set && providerId === data.provider;
  const save = useMutation({
    mutationFn: () => jarvis.setAiKey(providerId, model, apiKey.trim() || undefined),
    onSuccess: () => {
      setApiKey("");
      onSaved();
    },
  });
  const remove = useMutation({ mutationFn: jarvis.removeAiKey, onSuccess: onSaved });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  const chooseProvider = (id: string) => {
    setProviderId(id);
    setModel(
      id === data.provider && data.model
        ? data.model
        : (data.providers.find((p) => p.id === id)?.models[0]?.id ?? ""),
    );
  };
  const changed = apiKey.trim() !== "" || (keepsKey && model !== data.model);
  const label = provider?.label ?? "Cloud AI";

  return (
    <form className="mb-4 space-y-3" onSubmit={submit}>
      <Select
        id="ai-provider"
        label="Provider"
        value={providerId}
        onChange={(e) => chooseProvider(e.target.value)}
      >
        {data.providers.map((p) => (
          <option key={p.id} value={p.id}>
            {p.label}
          </option>
        ))}
      </Select>
      <Field
        id="ai-key"
        label={keepsKey ? `${label} API key (ending ${data.key_hint})` : `${label} API key`}
        type="password"
        autoComplete="off"
        placeholder={
          keepsKey
            ? "Leave blank to keep the current key"
            : providerId === "anthropic"
              ? "sk-ant-..."
              : "sk-..."
        }
        value={apiKey}
        onChange={(e) => setApiKey(e.target.value)}
      />
      <Select id="ai-model" label="Model" value={model} onChange={(e) => setModel(e.target.value)}>
        {models.map((m) => (
          <option key={m.id} value={m.id}>
            {m.label}
          </option>
        ))}
      </Select>
      <p className="text-xs text-slate-500">
        Create a key at {provider?.console}. Usage is billed to that account. The key is checked,
        then stored encrypted, and is never shown again.
        {data.key_set && !keepsKey && " Saving replaces the family's current key."}
      </p>
      <div className="flex gap-2">
        <Button type="submit" disabled={!changed || save.isPending}>
          {save.isPending ? "Checking…" : keepsKey ? "Save" : "Add key"}
        </Button>
        {data.key_set && (
          <Button
            type="button"
            variant="secondary"
            disabled={remove.isPending}
            onClick={() => remove.mutate()}
          >
            Remove key
          </Button>
        )}
      </div>
      <ErrorText error={save.error ?? remove.error} />
    </form>
  );
}

export default function AiSettingsCard() {
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: ["ai-settings"], queryFn: jarvis.getAiSettings });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["ai-settings"] });
  const save = useMutation({
    mutationFn: jarvis.setAiSettings,
    onSuccess: (data) => queryClient.setQueryData(["ai-settings"], data),
  });
  const data = settings.data;
  if (!data) return <ErrorText error={settings.error} />;
  const current = data.providers.find((p) => p.id === data.provider);
  const modelLabel = current?.models.find((m) => m.id === data.model)?.label ?? data.model;

  return (
    <Card title="AI and privacy">
      {!data.cloud_allowed ? (
        <p className="text-sm text-slate-600">
          All answers come from the AI running on this computer. Cloud AI is switched off on this
          Jarvis server (ALLOW_CLOUD_MODELS).
        </p>
      ) : (
        <>
          {data.can_change ? (
            <KeyForm
              key={`${data.provider}-${data.key_hint}-${data.model}`}
              data={data}
              onSaved={() => void refresh()}
            />
          ) : (
            <p className="mb-3 text-sm text-slate-600">
              {data.key_set
                ? `This family uses its own ${current?.label ?? "cloud AI"} account (${modelLabel}).`
                : "No cloud AI account is set up for this family."}{" "}
              Only the owner or an admin can change this.
            </p>
          )}
          <fieldset
            className="space-y-3"
            disabled={!data.can_change || !data.key_set || save.isPending}
          >
            <legend className="mb-2 text-sm text-slate-600">
              {data.key_set
                ? `When may the family use ${current?.label ?? "the cloud model"}?`
                : "Add a key to choose when the family may use cloud AI."}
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
        </>
      )}
      <ErrorText error={save.error} />
    </Card>
  );
}
