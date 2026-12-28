// Jarvis WhatsApp bridge (ADR 0008): one family's Jarvis number.
//
// Runs Jarvis's WhatsApp number as a linked device (like WhatsApp Web). It only moves
// text between WhatsApp and the Jarvis API; who someone is and what Jarvis replies are
// decided by Jarvis. Note: automating a personal account is against WhatsApp's terms and
// the number can be banned. Use the dedicated Jarvis SIM, never your own number.
//
// Jarvis runs one bridge per family (app/messaging/bridges.py), set up on the Connections
// page, where the QR code is shown to scan once: WhatsApp > Settings > Linked devices.
//
// Environment (set by Jarvis):
//   WHATSAPP_BRIDGE_SECRET  this family's shared secret (at least 32 characters)
//   JARVIS_API_URL          default http://127.0.0.1:8000
//   BRIDGE_PORT             default 3010 (listens on 127.0.0.1 only)
//   AUTH_DIR                default ./auth (the linked-device session; keep it private)
//   BRIDGE_ID               this family's bridge id (Jarvis sets it): messages go to
//                           /api/v1/webhooks/whatsapp-bridge/<BRIDGE_ID>
//   JARVIS_MANAGED          "1" when Jarvis runs the bridge itself (Connections page): the
//                           QR code and status are reported as JARVIS-STATUS lines on
//                           stdout instead of being drawn in the terminal

import { createServer } from "node:http";

import makeWASocket, {
  DisconnectReason,
  downloadMediaMessage,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from "@whiskeysockets/baileys";
import qrcode from "qrcode-terminal";

import { isGroup, messageInfo, messageText, senderPhone } from "./messages.mjs";
import { signedHeaders, verify } from "./signing.mjs";

const SECRET = process.env.WHATSAPP_BRIDGE_SECRET ?? "";
const JARVIS = (process.env.JARVIS_API_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
const PORT = Number(process.env.BRIDGE_PORT ?? 3010);
const AUTH_DIR = process.env.AUTH_DIR ?? "./auth";
// Big enough for a picture (the family's week, as a PNG, sent base64).
const MAX_BODY = 8 * 1024 * 1024;
const MAX_AUDIO = 10 * 1024 * 1024;
const BRIDGE_ID = process.env.BRIDGE_ID ?? "";
const WEBHOOK = `${JARVIS}/api/v1/webhooks/whatsapp-bridge/${encodeURIComponent(BRIDGE_ID)}`;
const MANAGED = process.env.JARVIS_MANAGED === "1";

// One machine-readable line per status change, for Jarvis when it runs the bridge.
function status(state, extra = {}) {
  if (MANAGED) console.log(`JARVIS-STATUS ${JSON.stringify({ state, ...extra })}`);
}

if (SECRET.length < 32 || !BRIDGE_ID) {
  console.error("Jarvis starts this bridge (Connections page > WhatsApp); it sets the secret and id.");
  process.exit(1);
}

// A silent logger: Baileys is chatty, and message content must not end up in logs.
const quiet = {
  level: "silent",
  child: () => quiet,
  trace() {}, debug() {}, info() {}, warn() {}, error() {}, fatal() {},
};

let sock = null;
let connected = false;

const groupNames = new Map(); // group id -> name, looked up once

async function groupName(jid) {
  if (!groupNames.has(jid)) {
    try {
      groupNames.set(jid, (await sock.groupMetadata(jid)).subject ?? "");
    } catch {
      groupNames.set(jid, "");
    }
  }
  return groupNames.get(jid);
}

function mentionsMe(mentions) {
  const mine = [sock?.user?.id, sock?.user?.lid]
    .filter(Boolean)
    .map((jid) => jid.split("@")[0].split(":")[0]);
  return mentions.some((jid) => mine.includes(String(jid).split("@")[0].split(":")[0]));
}

async function forward(msg) {
  const { remoteJid } = msg.key;
  // Private chats and groups Jarvis is in; never broadcasts, status updates, channels or
  // our own messages.
  if (msg.key.fromMe || !remoteJid || /@(broadcast|newsletter)$/.test(remoteJid)) return;
  const group = isGroup(remoteJid) ? remoteJid : "";
  const from = senderPhone(msg.key);
  if (!from) {
    console.warn("Skipped a message whose sender's phone number WhatsApp didn't share.");
    return;
  }
  const { type, text } = messageText(msg.message);
  // Voice notes are passed on (Jarvis transcribes them locally); 10 MB at most.
  let audio = "";
  if (type === "audio") {
    try {
      const buffer = await downloadMediaMessage(msg, "buffer", {});
      if (buffer.length <= MAX_AUDIO) audio = buffer.toString("base64");
    } catch {
      console.warn("Couldn't download a voice note.");
    }
  }
  const { forwarded, mentions } = messageInfo(msg.message);
  const body = JSON.stringify({
    id: msg.key.id,
    from,
    type,
    text,
    audio,
    forwarded,
    group,
    group_name: group ? await groupName(group) : "",
    mentioned: group ? mentionsMe(mentions) : false,
  });
  try {
    const response = await fetch(WEBHOOK, {
      method: "POST",
      headers: signedHeaders(SECRET, body),
      body,
    });
    if (!response.ok) console.warn(`Jarvis refused a message (${response.status}).`);
  } catch {
    console.warn("Couldn't reach Jarvis. Is the API running?");
  }
}

async function connect() {
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const { version } = await fetchLatestBaileysVersion();
  sock = makeWASocket({ version, auth: state, logger: quiet, markOnlineOnConnect: false });
  sock.ev.on("creds.update", saveCreds);
  sock.ev.on("connection.update", ({ connection, lastDisconnect, qr }) => {
    if (qr) {
      status("waiting_for_scan", { qr });
      if (!MANAGED) {
        console.log("Scan with the Jarvis phone: WhatsApp > Settings > Linked devices > Link a device");
        qrcode.generate(qr, { small: true });
      }
    }
    if (connection === "open") {
      connected = true;
      status("connected", { number: sock?.user?.id?.split(":")[0]?.split("@")[0] ?? "" });
      console.log("WhatsApp connected.");
    }
    if (connection === "close") {
      connected = false;
      const code = lastDisconnect?.error?.output?.statusCode;
      if (code === DisconnectReason.loggedOut) {
        status("logged_out");
        console.error(`Logged out. Delete ${AUTH_DIR} and start again to re-link.`);
        process.exit(1);
      }
      status("reconnecting");
      setTimeout(connect, 3000); // reconnect
    }
  });
  sock.ev.on("messages.upsert", ({ messages, type }) => {
    if (type !== "notify") return; // ignore history sync
    for (const msg of messages) void forward(msg);
  });
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on("data", (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY) {
        reject(new Error("too large"));
        req.destroy();
      } else chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks)));
    req.on("error", reject);
  });
}

const server = createServer(async (req, res) => {
  const reply = (status, data) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(data));
  };
  if (req.method === "GET" && req.url === "/health") return reply(200, { connected });
  if (req.method !== "POST" || req.url !== "/send") return reply(404, { error: "not found" });
  let body;
  try {
    body = await readBody(req);
  } catch {
    return reply(413, { error: "too large" });
  }
  if (!verify(SECRET, body, req.headers["x-jarvis-timestamp"], req.headers["x-jarvis-signature"])) {
    return reply(401, { error: "bad signature" });
  }
  let to;
  let group;
  let text;
  let image;
  try {
    ({ to, group, text, image } = JSON.parse(body.toString("utf8")));
  } catch {
    return reply(400, { error: "bad json" });
  }
  // To a person (digits) or to a group Jarvis is in (its id).
  const target = group ? (isGroup(group) ? group : null) : /^\d{8,15}$/.test(String(to)) ? `${to}@s.whatsapp.net` : null;
  // A picture (PNG, base64) with the text as its caption, or just the text.
  const picture = typeof image === "string" && image ? Buffer.from(image, "base64") : null;
  if (!target || (!picture && (typeof text !== "string" || !text))) {
    return reply(400, { error: "need to (digits) or group, and text or image" });
  }
  if (picture && (picture.length < 8 || picture.subarray(0, 8).toString("hex") !== "89504e470d0a1a0a")) {
    return reply(400, { error: "image must be a PNG" });
  }
  if (!connected || !sock) return reply(503, { error: "WhatsApp isn't connected" });
  try {
    const content = picture
      ? { image: picture, mimetype: "image/png", caption: String(text ?? "").slice(0, 1024) }
      : { text: text.slice(0, 4096) };
    const sent = await sock.sendMessage(target, content);
    return reply(200, { id: sent?.key?.id ?? null });
  } catch {
    return reply(502, { error: "WhatsApp didn't accept the message" });
  }
});

server.listen(PORT, "127.0.0.1", () => console.log(`Bridge listening on 127.0.0.1:${PORT}`));
void connect();
