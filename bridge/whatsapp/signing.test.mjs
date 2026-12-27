import assert from "node:assert/strict";
import { test } from "node:test";

import { sign, signedHeaders, verify } from "./signing.mjs";

const SECRET = "s".repeat(40);

test("signed requests verify", () => {
  const body = Buffer.from('{"to":"447700900111","text":"hi"}');
  const headers = signedHeaders(SECRET, body);
  assert.equal(verify(SECRET, body, headers["X-Jarvis-Timestamp"], headers["X-Jarvis-Signature"]), true);
});

test("tampered body, wrong secret or old timestamp is refused", () => {
  const body = Buffer.from('{"to":"447700900111","text":"hi"}');
  const now = Date.now();
  const { "X-Jarvis-Timestamp": ts, "X-Jarvis-Signature": sig } = signedHeaders(SECRET, body, now);
  assert.equal(verify(SECRET, Buffer.from('{"to":"1","text":"x"}'), ts, sig, now), false);
  assert.equal(verify("t".repeat(40), body, ts, sig, now), false);
  assert.equal(verify(SECRET, body, ts, sig, now + 301_000), false);
  assert.equal(verify(SECRET, body, ts, "nothex", now), false);
  assert.equal(verify(SECRET, body, undefined, sig, now), false);
});

test("matches the Python side's signatures byte for byte", () => {
  // From backend: whatsapp.sign("k", b"1700000000." + b'{"to":"447700900111"}')
  assert.equal(
    sign("k", "1700000000", Buffer.from('{"to":"447700900111"}')),
    "5b89b74db7bd3a837a0477f886ceb8e2e7584cdccc2a13922f9aa9aacc0c6581",
  );
});
