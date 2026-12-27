import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { VoiceSettings } from "../types/api";
import { Button, Card, ErrorText, Select } from "./ui";

async function play(blob: Blob): Promise<void> {
  const url = URL.createObjectURL(blob);
  const player = new Audio(url);
  player.onended = () => URL.revokeObjectURL(url);
  await player.play();
}

function speedLabel(speed: number): string {
  if (speed < 0.95) return "slower";
  if (speed > 1.05) return "faster";
  return "normal";
}

function VoiceForm({ data }: { data: VoiceSettings }) {
  const queryClient = useQueryClient();
  const [voice, setVoice] = useState(data.voice ?? data.voices[0]?.id ?? "");
  const [speed, setSpeed] = useState(data.speed);
  const save = useMutation({
    mutationFn: () => jarvis.setVoiceSettings(voice, speed),
    onSuccess: (saved) => queryClient.setQueryData(["voice-settings"], saved),
  });
  const preview = useMutation({
    mutationFn: async () => play(await jarvis.previewVoice(voice, speed)),
  });
  const changed = voice !== data.voice || speed !== data.speed;

  return (
    <div className="space-y-3">
      <Select
        id="voice-choice"
        label="Voice"
        value={voice}
        onChange={(e) => setVoice(e.target.value)}
      >
        {data.voices.map((v) => (
          <option key={v.id} value={v.id}>
            {v.label}
          </option>
        ))}
      </Select>
      <div className="space-y-1">
        <label htmlFor="voice-speed" className="block text-sm font-medium text-slate-700">
          Speed: {speed.toFixed(2)}× ({speedLabel(speed)})
        </label>
        <input
          id="voice-speed"
          type="range"
          className="w-full"
          min={data.min_speed}
          max={data.max_speed}
          step={0.05}
          value={speed}
          onChange={(e) => setSpeed(Number(e.target.value))}
        />
      </div>
      <div className="flex gap-2">
        <Button
          type="button"
          variant="secondary"
          disabled={preview.isPending || !voice}
          onClick={() => preview.mutate()}
        >
          {preview.isPending ? "Preparing…" : "▶ Preview"}
        </Button>
        <Button type="button" disabled={!changed || save.isPending} onClick={() => save.mutate()}>
          Save
        </Button>
      </div>
      <ErrorText error={save.error ?? preview.error} />
    </div>
  );
}

/** The family's spoken-reply voice and speed (owners and admins change it). */
export default function VoiceSettingsCard() {
  const { membership } = useAuth();
  const settings = useQuery({ queryKey: ["voice-settings"], queryFn: jarvis.getVoiceSettings });
  const data = settings.data;
  if (membership?.is_child) return null;
  if (!data) return <ErrorText error={settings.error} />;
  if (!data.available) return null; // spoken replies aren't set up on this Jarvis

  const current = data.voices.find((v) => v.id === data.voice)?.label ?? data.voice;
  return (
    <Card title="Voice">
      <p className="mb-3 text-sm text-slate-600">
        How Jarvis sounds when it reads replies aloud. Speech is made on this computer.
      </p>
      {data.can_change ? (
        <VoiceForm key={`${data.voice}-${data.speed}`} data={data} />
      ) : (
        <p className="text-sm text-slate-600">
          {current}, at {data.speed.toFixed(2)}× speed. Only the owner or an admin can change this.
        </p>
      )}
    </Card>
  );
}
