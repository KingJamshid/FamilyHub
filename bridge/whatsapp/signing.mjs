// Request signing shared with backend/app/messaging/whatsapp.py (bridge_headers /
// bridge_request_valid): HMAC-SHA256 over "<unix seconds>.<body>", with a 5-minute window.

import { createHmac, timingSafeEqual } from "node:crypto";

export const MAX_AGE_SECONDS = 300;

export function sign(secret, timestamp, body) {
  return createHmac("sha256", secret).update(`${timestamp}.`).update(body).digest("hex");
}

export function signedHeaders(secret, body, now = Date.now()) {
  const timestamp = String(Math.floor(now / 1000));
  return {
    "Content-Type": "application/json",
    "X-Jarvis-Timestamp": timestamp,
    "X-Jarvis-Signature": sign(secret, timestamp, body),
  };
}

export function verify(secret, body, timestamp, signature, now = Date.now()) {
  if (!secret || !/^\d+$/.test(timestamp ?? "") || typeof signature !== "string") return false;
  if (Math.abs(now / 1000 - Number(timestamp)) > MAX_AGE_SECONDS) return false;
  const expected = Buffer.from(sign(secret, timestamp, body), "hex");
  const given = Buffer.from(signature, "hex");
  return given.length === expected.length && timingSafeEqual(given, expected);
}
