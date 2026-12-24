// Web push on this device (backend/app/messaging/push.py). Free, so reminders can reach
// people who haven't messaged Jarvis on WhatsApp in the last 24 hours.
//
// On iPhone, push works only once Jarvis is added to the Home Screen (iOS 16.4+).

import { subscribePush, unsubscribePush } from "./jarvis";

const STORAGE_KEY = "jarvis.push-subscription-id";

export function pushSupported(): boolean {
  return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
}

function keyBytes(base64Url: string): Uint8Array<ArrayBuffer> {
  const padded = (base64Url + "=".repeat((4 - (base64Url.length % 4)) % 4))
    .replace(/-/g, "+")
    .replace(/_/g, "/");
  const raw = atob(padded);
  const bytes = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  return bytes;
}

async function registration(): Promise<ServiceWorkerRegistration> {
  await navigator.serviceWorker.register("/sw.js");
  return navigator.serviceWorker.ready;
}

export async function pushEnabledHere(): Promise<boolean> {
  if (!pushSupported()) return false;
  const existing = await navigator.serviceWorker.getRegistration("/");
  const subscription = await existing?.pushManager.getSubscription();
  return Boolean(subscription) && Notification.permission === "granted";
}

export async function enablePush(publicKey: string): Promise<void> {
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    throw new Error(
      "Notifications are blocked for this site. Allow them in your browser settings.",
    );
  }
  const reg = await registration();
  const subscription =
    (await reg.pushManager.getSubscription()) ??
    (await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: keyBytes(publicKey),
    }));
  const json = subscription.toJSON();
  const saved = await subscribePush({
    endpoint: subscription.endpoint,
    keys: { p256dh: json.keys?.p256dh ?? "", auth: json.keys?.auth ?? "" },
    device_label: navigator.userAgent.slice(0, 120),
  });
  localStorage.setItem(STORAGE_KEY, saved.id);
}

export async function disablePush(): Promise<void> {
  const id = localStorage.getItem(STORAGE_KEY);
  if (id) {
    await unsubscribePush(id).catch(() => undefined); // already gone is fine
    localStorage.removeItem(STORAGE_KEY);
  }
  const existing = await navigator.serviceWorker.getRegistration("/");
  await (await existing?.pushManager.getSubscription())?.unsubscribe();
}
