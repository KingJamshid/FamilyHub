// Spoken replies: the preference (per browser) and playback.

import * as jarvis from "./jarvis";

export const SPEAK_KEY = "jarvis.speak-replies";

export function speakRepliesEnabled(): boolean {
  return localStorage.getItem(SPEAK_KEY) === "1";
}

/** Play an assistant reply aloud (Piper, on the Jarvis server). */
export async function playReply(messageId: string): Promise<void> {
  const audio = await jarvis.speakMessage(messageId);
  const url = URL.createObjectURL(audio);
  const player = new Audio(url);
  player.onended = () => URL.revokeObjectURL(url);
  await player.play();
}
