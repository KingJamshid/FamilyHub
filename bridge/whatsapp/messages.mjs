// Reading WhatsApp messages (Baileys message objects) into what Jarvis needs.

import { isPnUser } from "@whiskeysockets/baileys";

export function isGroup(jid) {
  return typeof jid === "string" && jid.endsWith("@g.us");
}

// The sender's phone number, or null. WhatsApp increasingly addresses people by an
// anonymous "LID"; the phone number then arrives as remoteJidAlt (or, in a group, as
// participantAlt).
export function senderPhone(key) {
  const candidates = isGroup(key.remoteJid)
    ? [key.participantAlt, key.participant, key.senderPn]
    : [key.remoteJidAlt, key.remoteJid, key.senderPn];
  for (const jid of candidates) {
    if (jid && isPnUser(jid)) return jid.split("@")[0].split(":")[0];
  }
  return null;
}

function contextOf(message) {
  if (!message) return undefined;
  for (const value of Object.values(message)) {
    if (value && typeof value === "object" && value.contextInfo) return value.contextInfo;
  }
  return undefined;
}

// Forwarded, and who was @mentioned (for "is this addressed to Jarvis?").
export function messageInfo(message) {
  const context = contextOf(message);
  return {
    forwarded: Boolean(context?.isForwarded || (context?.forwardingScore ?? 0) > 0),
    mentions: Array.isArray(context?.mentionedJid) ? context.mentionedJid : [],
  };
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
