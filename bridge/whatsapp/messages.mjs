// Reading WhatsApp messages (Baileys message objects) into what Jarvis needs.

import { isPnUser } from "@whiskeysockets/baileys";

// The sender's phone number, or null. WhatsApp increasingly addresses people by an
// anonymous "LID"; the phone number then arrives as remoteJidAlt.
export function senderPhone(key) {
  for (const jid of [key.remoteJidAlt, key.remoteJid, key.senderPn]) {
    if (jid && isPnUser(jid)) return jid.split("@")[0].split(":")[0];
  }
  return null;
}

export function messageText(message) {
  if (!message) return { type: "unknown", text: "" };
  if (message.conversation) return { type: "text", text: message.conversation };
  if (message.extendedTextMessage?.text) {
    return { type: "text", text: message.extendedTextMessage.text };
  }
  const kind = Object.keys(message).find((k) => k.endsWith("Message")) ?? "unknown";
  return { type: kind.replace(/Message$/, ""), text: "" };
}
