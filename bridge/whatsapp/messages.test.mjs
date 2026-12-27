import assert from "node:assert/strict";
import { test } from "node:test";

import { isGroup, messageInfo, messageText, senderPhone } from "./messages.mjs";

test("phone numbers come from the phone-number JID, even when WhatsApp uses a LID", () => {
  assert.equal(senderPhone({ remoteJid: "447700900111@s.whatsapp.net" }), "447700900111");
  assert.equal(
    senderPhone({ remoteJid: "123456789@lid", remoteJidAlt: "447700900111@s.whatsapp.net" }),
    "447700900111",
  );
  assert.equal(senderPhone({ remoteJid: "123456789@lid" }), null);
});

test("text and other message types", () => {
  assert.deepEqual(messageText({ conversation: "hi" }), { type: "text", text: "hi" });
  assert.deepEqual(messageText({ extendedTextMessage: { text: "link" } }), { type: "text", text: "link" });
  assert.deepEqual(messageText({ audioMessage: {} }), { type: "audio", text: "" });
  assert.deepEqual(messageText(undefined), { type: "unknown", text: "" });
});

test("in a group, the sender is the participant", () => {
  const key = {
    remoteJid: "120363000000000000@g.us",
    participant: "987654321@lid",
    participantAlt: "447700900222@s.whatsapp.net",
  };
  assert.equal(isGroup(key.remoteJid), true);
  assert.equal(senderPhone(key), "447700900222");
  assert.equal(senderPhone({ remoteJid: "120363000000000000@g.us", participant: "1@lid" }), null);
});

test("forwards and mentions are read from the message's context", () => {
  const forwarded = { extendedTextMessage: { text: "trip", contextInfo: { isForwarded: true, forwardingScore: 1 } } };
  assert.deepEqual(messageInfo(forwarded), { forwarded: true, mentions: [] });
  const mention = { extendedTextMessage: { text: "@J hi", contextInfo: { mentionedJid: ["447700900100@s.whatsapp.net"] } } };
  assert.deepEqual(messageInfo(mention), { forwarded: false, mentions: ["447700900100@s.whatsapp.net"] });
  assert.deepEqual(messageInfo({ conversation: "plain" }), { forwarded: false, mentions: [] });
});
