import assert from "node:assert/strict";
import { test } from "node:test";

import { messageText, senderPhone } from "./messages.mjs";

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
