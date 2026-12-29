import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import { Button, ErrorText } from "../components/ui";
import VoiceButton, { SpeakToggle } from "../components/VoiceButton";
import { type ChatEvent, ChatSocket } from "../services/chatSocket";
import * as jarvis from "../services/jarvis";
import { playReply, speakRepliesEnabled } from "../services/voice";
import { useAuth } from "../stores/auth";
import type { ChatMessageRecord, ChatSource, PendingConfirmation } from "../types/api";

interface LiveReply {
  content: string;
  status: string | null;
  activity: string | null;
  sources: ChatSource[];
  model: string | null;
  error: string | null;
}

const EMPTY_REPLY: LiveReply = {
  content: "",
  status: null,
  activity: null,
  sources: [],
  model: null,
  error: null,
};

// What the user sees while Jarvis uses a tool (names arrive as e.g. "email.search").
const TOOL_LABELS: Record<string, [label: string, doing: string]> = {
  "web.search": ["Web search", "Searching the web…"],
  "web.fetch": ["Web page", "Reading a web page…"],
  "calendar.list": ["Calendar", "Checking the calendar…"],
  "calendar.create": ["Calendar", "Adding to your calendar…"],
  "calendar.update": ["Calendar change", "Preparing a calendar change…"],
  "calendar.delete": ["Calendar change", "Preparing a calendar change…"],
  "email.search": ["Email", "Searching your email…"],
  "email.read": ["Email", "Reading an email…"],
  "email.draft": ["Email draft", "Writing a draft…"],
  "email.send": ["Email", "Preparing an email…"],
};

const TOOL_STATUS: Record<string, string> = {
  confirmation_required: "needs your OK",
  approval_required: "needs a parent",
  error: "failed",
  denied: "not allowed",
  invalid: "failed",
};

function toolName(name: string): string {
  return name.replace("_", ".");
}

function sourceIcon(kind: ChatSource["kind"]): string {
  return { document: "📄", fact: "📌", memory: "🧠", tool: "🔧", calendar: "📅" }[kind];
}

function Sources({ sources, model }: { sources: ChatSource[]; model: string | null }) {
  if (sources.length === 0 && !model) return null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1 text-xs text-slate-500">
      {sources.map((s, i) => (
        <span
          key={`${s.kind}-${s.id}-${i}`}
          data-testid={s.kind === "tool" ? "tool-source" : undefined}
          className="rounded-full bg-slate-100 px-2 py-0.5"
        >
          {sourceIcon(s.kind)}{" "}
          {s.kind === "tool" ? (TOOL_LABELS[s.label]?.[0] ?? s.label) : s.label}
          {s.scope === "family" ? " · family" : ""}
          {s.kind === "tool" && TOOL_STATUS[s.scope] ? ` · ${TOOL_STATUS[s.scope]}` : ""}
        </span>
      ))}
      {model && (
        <span className="ml-1 text-slate-400">{model.replace(/^[^/]+\//, "")} · local</span>
      )}
    </div>
  );
}

function Bubble({ message }: { message: ChatMessageRecord }) {
  const mine = message.role === "user";
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div
        data-testid={mine ? "user-message" : "assistant-message"}
        className={`max-w-[85%] whitespace-pre-wrap rounded-2xl px-4 py-2 text-base md:max-w-[80%] md:text-sm ${
          mine
            ? "bg-indigo-600 text-white"
            : message.status === "error"
              ? "bg-amber-50 text-amber-900"
              : "bg-white shadow-sm"
        }`}
      >
        <span data-testid="assistant-text">
          {message.content || (message.status === "cancelled" ? "(stopped)" : "")}
        </span>
        {!mine && <Sources sources={message.sources} model={message.model} />}
      </div>
    </div>
  );
}

function ConfirmationCard({
  confirmation,
  onDecided,
}: {
  confirmation: PendingConfirmation;
  onDecided: () => void;
}) {
  const decide = useMutation({
    mutationFn: (confirm: boolean) => jarvis.decideConfirmation(confirmation.id, confirm),
    onSuccess: onDecided,
    onError: onDecided, // e.g. expired: refresh so the stale card goes away
  });
  return (
    <div className="flex justify-start">
      <div
        data-testid="confirmation"
        className="max-w-[80%] rounded-2xl border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm"
      >
        <p className="text-xs font-semibold uppercase tracking-wide text-indigo-700">
          Needs your OK
        </p>
        <p className="mt-1 whitespace-pre-wrap text-slate-800">{confirmation.summary}</p>
        <div className="mt-3 flex gap-2">
          <Button disabled={decide.isPending} onClick={() => decide.mutate(true)}>
            Confirm
          </Button>
          <Button
            variant="secondary"
            disabled={decide.isPending}
            onClick={() => decide.mutate(false)}
          >
            Cancel
          </Button>
        </div>
        <ErrorText error={decide.error} />
      </div>
    </div>
  );
}

export default function ChatPage() {
  const { activeMembership, me } = useAuth();
  const tenantId = activeMembership?.tenant_id;
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [conversationId, setConversationId] = useState<string | null>(null);
  // A link can open a new chat with a message ready to send ("Plan this week").
  const [draft, setDraft] = useState(() => params.get("draft") ?? "");
  // Asked on Home (/chat?draft=…&send=1): send it as soon as the chat is open.
  const sendOnOpen = useRef(params.get("send") === "1" ? (params.get("draft") ?? "") : "");
  const [showHistory, setShowHistory] = useState(false);
  useEffect(() => {
    if (params.has("draft")) setParams({}, { replace: true });
  }, [params, setParams]);
  const [pending, setPending] = useState<string | null>(null);
  const [reply, setReply] = useState<LiveReply | null>(null);
  const [error, setError] = useState<unknown>(null);
  const socket = useRef<ChatSocket | null>(null);
  const conversationRef = useRef<string | null>(null);
  const list = useRef<HTMLDivElement | null>(null);

  const conversations = useQuery({
    queryKey: ["conversations", tenantId],
    queryFn: jarvis.listConversations,
  });
  const messages = useQuery({
    queryKey: ["messages", conversationId],
    queryFn: () => jarvis.listMessages(conversationId ?? ""),
    enabled: Boolean(conversationId),
  });
  const confirmations = useQuery({
    queryKey: ["confirmations", conversationId],
    queryFn: () => jarvis.listConfirmations(conversationId ?? ""),
    enabled: Boolean(conversationId),
  });
  const remove = useMutation({
    mutationFn: jarvis.deleteConversation,
    onSuccess: () => {
      setConversationId(null);
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
  });

  /** Delete a chat, after a check: on a touch screen a stray tap is easy. */
  function deleteChat(id: string, title: string) {
    if (window.confirm(`Delete “${title}”? This can't be undone.`)) remove.mutate(id);
  }

  useEffect(() => {
    const handle = (event: ChatEvent) => {
      switch (event.type) {
        case "conversation":
          conversationRef.current = event.conversation_id;
          break;
        case "status":
          setReply((r) => ({ ...(r ?? EMPTY_REPLY), status: event.status }));
          break;
        case "context":
          setReply((r) => ({ ...(r ?? EMPTY_REPLY), sources: event.sources, model: event.model }));
          break;
        case "tool_started":
          setReply((r) => ({
            ...(r ?? EMPTY_REPLY),
            activity: TOOL_LABELS[toolName(event.tool)]?.[1] ?? "Working on it…",
          }));
          break;
        case "tool_completed":
          setReply((r) => ({ ...(r ?? EMPTY_REPLY), activity: null }));
          break;
        case "token":
          setReply((r) => ({
            ...(r ?? EMPTY_REPLY),
            content: (r?.content ?? "") + event.content,
            status: null,
          }));
          break;
        case "error":
          setReply((r) => ({ ...(r ?? EMPTY_REPLY), error: event.message, status: null }));
          break;
        case "done": {
          const id = conversationRef.current;
          if (speakRepliesEnabled() && event.status === "complete") {
            void playReply(event.message_id).catch(() => undefined);
          }
          setConversationId(id);
          void queryClient.invalidateQueries({ queryKey: ["confirmations", id] });
          void queryClient.invalidateQueries({ queryKey: ["messages", id] }).then(() => {
            setPending(null);
            setReply(null);
          });
          void queryClient.invalidateQueries({ queryKey: ["conversations"] });
          break;
        }
        default:
          break;
      }
    };
    socket.current = new ChatSocket(handle);
    return () => socket.current?.close();
  }, [queryClient]);

  useEffect(() => {
    // Scroll only the message list (scrollIntoView would also scroll the page around it).
    const el = list.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [messages.data, reply?.content, pending]);

  const busy = pending !== null;

  async function sendText(content: string) {
    if (!content || busy) return;
    setDraft("");
    setError(null);
    setPending(content);
    setReply({ ...EMPTY_REPLY, status: "retrieving" });
    conversationRef.current = conversationId;
    try {
      await socket.current?.send(content, conversationId);
    } catch (err) {
      setError(err);
      setPending(null);
      setReply(null);
    }
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    await sendText(draft.trim());
  }

  useEffect(() => {
    const asked = sendOnOpen.current.trim();
    if (!asked) return;
    // After the socket effect above has run (effects run in order). Taken only when sent,
    // so an effect run that's cleaned up straight away (React's dev check) doesn't lose it.
    const timer = window.setTimeout(() => {
      sendOnOpen.current = "";
      void sendText(asked);
    }, 0);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on open
  }, []);

  const statusText = reply?.activity
    ? reply.activity
    : reply?.status === "retrieving"
      ? "Looking through what I know…"
      : reply?.status === "thinking"
        ? "Thinking…"
        : null;

  return (
    <div className="grid min-h-0 flex-1 grid-rows-[minmax(0,1fr)] gap-4 md:grid-cols-[220px_1fr]">
      <aside className="hidden flex-col gap-1 overflow-y-auto md:flex">
        <Button
          variant="secondary"
          onClick={() => {
            setConversationId(null);
            setReply(null);
          }}
        >
          New chat
        </Button>
        {conversations.data?.map((c) => (
          <div key={c.id} className="group flex items-center">
            <button
              className={`flex-1 truncate rounded-md px-3 py-1.5 text-left text-sm ${
                c.id === conversationId
                  ? "bg-indigo-50 font-medium text-indigo-700"
                  : "hover:bg-slate-100"
              }`}
              onClick={() => setConversationId(c.id)}
              title={c.title}
            >
              {c.title}
            </button>
            {/* With a mouse it shows on hover; a touch screen (the kitchen iPad) can't
                hover, so there it's always shown, big enough to tap. */}
            <button
              aria-label={`Delete ${c.title}`}
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md text-lg text-slate-400 hover:text-red-600 [@media(hover:hover)]:hidden [@media(hover:hover)]:h-auto [@media(hover:hover)]:w-auto [@media(hover:hover)]:px-1 [@media(hover:hover)]:group-hover:flex"
              onClick={() => deleteChat(c.id, c.title)}
            >
              ×
            </button>
          </div>
        ))}
      </aside>

      <section className="-mx-4 -mt-4 flex min-h-0 flex-col bg-slate-50 md:m-0 md:rounded-xl md:border md:border-slate-200">
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-slate-200 bg-white px-1 md:hidden">
          <button
            type="button"
            aria-label="Earlier chats"
            className="flex h-11 w-11 items-center justify-center text-slate-700"
            onClick={() => setShowHistory(true)}
          >
            <svg
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              aria-hidden="true"
            >
              <path d="M4 6h16M4 12h16M4 18h10" />
            </svg>
          </button>
          <h1 className="truncate px-2 text-[17px] font-semibold text-slate-900">
            {conversations.data?.find((c) => c.id === conversationId)?.title ?? "Jarvis"}
          </h1>
          <button
            type="button"
            aria-label="New chat"
            className="flex h-11 w-11 items-center justify-center text-slate-700"
            onClick={() => {
              setConversationId(null);
              setReply(null);
            }}
          >
            <svg
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M12 20h9" />
              <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z" />
            </svg>
          </button>
        </header>
        {showHistory && (
          <div
            className="fixed inset-0 z-40 flex flex-col md:hidden"
            role="dialog"
            aria-label="Earlier chats"
          >
            <button
              type="button"
              aria-label="Close"
              className="absolute inset-0 bg-slate-900/40"
              onClick={() => setShowHistory(false)}
            />
            <div className="pt-safe relative mt-auto max-h-[75dvh] overflow-y-auto rounded-t-2xl bg-white p-4 pb-8">
              <p className="mb-2 text-sm font-semibold text-slate-500">Earlier chats</p>
              {conversations.data?.length === 0 && (
                <p className="text-sm text-slate-500">No chats yet.</p>
              )}
              {conversations.data?.map((c) => (
                <div key={c.id} className="flex items-center gap-1">
                  <button
                    type="button"
                    className={`min-w-0 flex-1 truncate rounded-lg px-3 py-3 text-left text-base ${
                      c.id === conversationId
                        ? "bg-indigo-50 font-medium text-indigo-700"
                        : "text-slate-800"
                    }`}
                    onClick={() => {
                      setConversationId(c.id);
                      setShowHistory(false);
                    }}
                  >
                    {c.title}
                  </button>
                  <button
                    type="button"
                    aria-label={`Delete ${c.title}`}
                    className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-slate-400 hover:text-red-600"
                    onClick={() => deleteChat(c.id, c.title)}
                  >
                    <svg
                      width="20"
                      height="20"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      aria-hidden="true"
                    >
                      <path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6" />
                    </svg>
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
        <div ref={list} className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3 md:p-4">
          {!conversationId && !pending && (
            <div className="mt-16 text-center text-slate-500">
              <p className="text-lg font-medium text-slate-700">
                Hi {me?.user.display_name}, how can I help?
              </p>
              <p className="mt-2 text-sm">
                Ask me anything, or say <i>“Remember that…”</i> to save something for later.
              </p>
            </div>
          )}
          {conversationId && messages.data?.map((m) => <Bubble key={m.id} message={m} />)}
          {conversationId &&
            !pending &&
            confirmations.data?.map((c) => (
              <ConfirmationCard
                key={c.id}
                confirmation={c}
                onDecided={() => {
                  void queryClient.invalidateQueries({
                    queryKey: ["confirmations", conversationId],
                  });
                  void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] });
                }}
              />
            ))}
          {pending && (
            <>
              <Bubble
                message={{
                  id: "pending-user",
                  role: "user",
                  content: pending,
                  status: "complete",
                  model: null,
                  routing_reason: null,
                  sources: [],
                  created_at: "",
                }}
              />
              <div className="flex justify-start">
                <div
                  data-testid="assistant-message"
                  className={`max-w-[85%] whitespace-pre-wrap rounded-2xl px-4 py-2 text-base md:max-w-[80%] md:text-sm ${
                    reply?.error ? "bg-amber-50 text-amber-900" : "bg-white shadow-sm"
                  }`}
                >
                  {reply?.content || reply?.error || (
                    <span className="text-slate-400">{statusText ?? "…"}</span>
                  )}
                  {reply && <Sources sources={reply.sources} model={reply.model} />}
                </div>
              </div>
            </>
          )}
        </div>
        <form
          className="flex items-center gap-2 bg-slate-50 px-3 py-2 md:border-t md:border-slate-200 md:bg-white md:p-3"
          onSubmit={(e) => void onSubmit(e)}
        >
          <input
            aria-label="Message Jarvis"
            className="h-11 min-w-0 flex-1 rounded-full border border-slate-300 bg-white px-4 text-base md:h-auto md:rounded-lg md:px-3 md:py-2 md:text-sm"
            placeholder="Message Jarvis…"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            disabled={busy}
          />
          <VoiceButton
            conversationId={conversationId}
            disabled={busy}
            onStart={() => {
              setError(null);
              setPending("🎤 …");
              setReply({ ...EMPTY_REPLY, status: "thinking" });
            }}
            onDone={(result) => {
              setConversationId(result.conversation_id);
              void queryClient.invalidateQueries({ queryKey: ["conversations"] });
              void queryClient.invalidateQueries({
                queryKey: ["confirmations", result.conversation_id],
              });
              void queryClient
                .invalidateQueries({ queryKey: ["messages", result.conversation_id] })
                .then(() => {
                  setPending(null);
                  setReply(null);
                });
              if (speakRepliesEnabled()) void playReply(result.message.id).catch(() => undefined);
            }}
            onError={(err) => {
              setError(err);
              setPending(null);
              setReply(null);
            }}
          />
          {busy ? (
            <Button type="button" variant="secondary" onClick={() => socket.current?.cancel()}>
              Stop
            </Button>
          ) : (
            <Button type="submit" disabled={!draft.trim()}>
              Send
            </Button>
          )}
        </form>
        <div className="flex justify-end px-3 pb-2">
          <SpeakToggle />
        </div>
        <ErrorText error={error} />
      </section>
    </div>
  );
}
