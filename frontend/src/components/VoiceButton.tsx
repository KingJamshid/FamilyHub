import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";

import * as jarvis from "../services/jarvis";
import { SPEAK_KEY, speakRepliesEnabled } from "../services/voice";
import type { ChatResponse } from "../types/api";

export function SpeakToggle() {
  const config = useQuery({ queryKey: ["voice-config"], queryFn: jarvis.voiceConfig });
  const [on, setOn] = useState(speakRepliesEnabled);
  if (!config.data?.speak) return null;
  return (
    <label className="flex items-center gap-1 text-xs text-slate-500">
      <input
        type="checkbox"
        checked={on}
        onChange={(e) => {
          setOn(e.target.checked);
          localStorage.setItem(SPEAK_KEY, e.target.checked ? "1" : "0");
        }}
      />
      Read replies aloud
    </label>
  );
}

/** Push-to-talk: click to record, click again to send. Transcribed on the Jarvis server. */
export default function VoiceButton({
  conversationId,
  disabled,
  onStart,
  onDone,
  onError,
}: {
  conversationId: string | null;
  disabled: boolean;
  onStart: () => void;
  onDone: (reply: ChatResponse & { transcript: string }) => void;
  onError: (error: unknown) => void;
}) {
  const config = useQuery({ queryKey: ["voice-config"], queryFn: jarvis.voiceConfig });
  const [recording, setRecording] = useState(false);
  const recorder = useRef<MediaRecorder | null>(null);

  if (!config.data?.listen || typeof MediaRecorder === "undefined") return null;

  async function start() {
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      onError(error);
      return;
    }
    const chunks: Blob[] = [];
    const rec = new MediaRecorder(stream);
    rec.ondataavailable = (e) => chunks.push(e.data);
    rec.onstop = () => {
      stream.getTracks().forEach((t) => t.stop());
      const audio = new Blob(chunks, { type: rec.mimeType || "audio/webm" });
      onStart();
      jarvis.sendVoice(audio, conversationId).then(onDone, onError);
    };
    recorder.current = rec;
    rec.start();
    setRecording(true);
  }

  function stop() {
    recorder.current?.stop();
    recorder.current = null;
    setRecording(false);
  }

  return (
    <button
      type="button"
      disabled={disabled && !recording}
      onClick={() => void (recording ? stop() : start())}
      aria-label={recording ? "Stop recording and send" : "Speak to Jarvis"}
      className={`rounded-lg px-3 py-2 text-sm font-medium ${
        recording
          ? "animate-pulse bg-red-600 text-white"
          : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
      }`}
    >
      {recording ? "■ Send" : "🎤"}
    </button>
  );
}
