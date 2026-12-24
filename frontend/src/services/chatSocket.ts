// Streaming chat over WebSocket (backend/app/api/websocket.py).
//
// The access token is sent as the first message (never in the URL), and re-sent before
// each user message so the server re-validates identity and tenant for every turn.

import type { ChatSource } from "../types/api";
import { freshAccessToken } from "./api";

export type ChatEvent =
  | { type: "ready" }
  | { type: "conversation"; conversation_id: string; title: string }
  | { type: "user_message"; message_id: string }
  | { type: "status"; status: "retrieving" | "thinking" }
  | { type: "context"; sources: ChatSource[]; model: string | null; reason: string | null }
  | { type: "token"; content: string }
  | { type: "tool_started"; tool: string }
  | { type: "tool_completed"; tool: string; status: string }
  | { type: "confirmation_required"; confirmation_id: string; tool: string; summary: string }
  | { type: "approval_required"; approval_id: string; tool: string; summary: string }
  | { type: "done"; message_id: string; status: string }
  | { type: "error"; code: string; message: string };

export class ChatSocket {
  private socket: WebSocket | null = null;
  private ready: Promise<void> | null = null;

  constructor(private readonly onEvent: (event: ChatEvent) => void) {}

  private url(): string {
    const scheme = window.location.protocol === "https:" ? "wss" : "ws";
    return `${scheme}://${window.location.host}/api/v1/chat/ws`;
  }

  private connect(): Promise<void> {
    if (this.ready && this.socket?.readyState === WebSocket.OPEN) return this.ready;
    this.ready = new Promise<void>((resolve, reject) => {
      const socket = new WebSocket(this.url());
      this.socket = socket;
      socket.onopen = () => {
        void freshAccessToken().then((token) => {
          socket.send(JSON.stringify({ type: "auth", token: token ?? "" }));
        });
      };
      socket.onmessage = (message: MessageEvent<string>) => {
        const event = JSON.parse(message.data) as ChatEvent;
        if (event.type === "ready") resolve();
        else this.onEvent(event);
      };
      socket.onerror = () => reject(new Error("Couldn't connect to Jarvis."));
      socket.onclose = () => {
        this.socket = null;
        this.ready = null;
      };
    });
    return this.ready;
  }

  async send(content: string, conversationId: string | null): Promise<void> {
    await this.connect();
    const token = await freshAccessToken();
    this.socket?.send(JSON.stringify({ type: "auth", token: token ?? "" }));
    this.socket?.send(
      JSON.stringify({
        type: "user_message",
        content,
        ...(conversationId ? { conversation_id: conversationId } : {}),
      }),
    );
  }

  cancel(): void {
    this.socket?.send(JSON.stringify({ type: "cancel" }));
  }

  close(): void {
    this.socket?.close();
    this.socket = null;
    this.ready = null;
  }
}
