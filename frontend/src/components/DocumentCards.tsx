import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { DocumentCard } from "../types/api";
import { Button, Card, ErrorText, Field, Select, Spinner } from "./ui";

const KINDS = [
  "insurance",
  "mot",
  "service",
  "warranty",
  "rental",
  "tenancy",
  "membership",
  "subscription",
  "licence",
  "passport",
  "school",
  "medical",
  "finance",
  "utility",
  "other",
] as const;
const LABELS = ["renews", "expires", "due", "ends"] as const;

function niceDate(value: string | null): string {
  if (!value) return "";
  return new Date(`${value}T12:00:00`).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

async function openFile(card: DocumentCard) {
  const blob = await jarvis.downloadObject(card.stored_object_id);
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = card.filename.split("/").pop() ?? "document";
  link.click();
  URL.revokeObjectURL(link.href);
}

/** What the card said before the document changed, where it's different. */
function Changes({ card }: { card: DocumentCard }) {
  const before = card.previous;
  if (!before) return null;
  const fields: [string, unknown, unknown][] = [
    ["Reference", before.reference, card.reference],
    ["Provider", before.provider, card.provider],
    ["Date", before.end_date, card.end_date],
    ["Title", before.title, card.title],
  ];
  const changed = fields.filter(([, was, now]) => (was ?? "") !== (now ?? ""));
  if (changed.length === 0) return null;
  return (
    <p className="rounded bg-amber-50 px-3 py-2 text-xs text-amber-900">
      The document changed.{" "}
      {changed.map(([label, was]) => `${label} was ${String(was || "empty")}`).join("; ")}.
    </p>
  );
}

function CardForm({ card, onDone }: { card: DocumentCard; onDone?: () => void }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState({
    kind: card.kind,
    title: card.title,
    provider: card.provider,
    reference: card.reference,
    start_date: card.start_date ?? "",
    end_date: card.end_date ?? "",
    end_label: card.end_label,
    summary: card.summary,
    details: card.details,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["documents", "cards"] });
  const save = useMutation({
    mutationFn: (confirm: boolean) =>
      jarvis.saveDocumentCard(card.id, {
        ...form,
        start_date: form.start_date || null,
        end_date: form.end_date || null,
        details: form.details.filter((d) => d.label.trim() && d.value.trim()),
        confirm,
      }),
    onSuccess: () => {
      void refresh();
      onDone?.();
    },
  });
  const dismiss = useMutation({
    mutationFn: () => jarvis.dismissDocumentCard(card.id),
    onSuccess: refresh,
  });
  const reread = useMutation({ mutationFn: () => jarvis.rereadDocumentCard(card.id) });
  const set = (patch: Partial<typeof form>) => setForm((f) => ({ ...f, ...patch }));
  const id = (name: string) => `card-${card.id}-${name}`;

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    save.mutate(true);
  }

  return (
    <form className="space-y-3" onSubmit={onSubmit}>
      <Changes card={card} />
      <div className="grid gap-3 md:grid-cols-2">
        <Field
          id={id("title")}
          label="What it is"
          value={form.title}
          onChange={(e) => set({ title: e.target.value })}
          required
        />
        <Select
          id={id("kind")}
          label="Type"
          value={form.kind}
          onChange={(e) => set({ kind: e.target.value as DocumentCard["kind"] })}
        >
          {KINDS.map((k) => (
            <option key={k} value={k}>
              {k === "mot" ? "MOT" : k.charAt(0).toUpperCase() + k.slice(1)}
            </option>
          ))}
        </Select>
        <Field
          id={id("provider")}
          label="Provider"
          value={form.provider}
          onChange={(e) => set({ provider: e.target.value })}
        />
        <Field
          id={id("reference")}
          label="Policy / reference number"
          value={form.reference}
          onChange={(e) => set({ reference: e.target.value })}
        />
        <div className="flex gap-2">
          <div className="w-32">
            <Select
              id={id("label")}
              label="Key date"
              value={form.end_label}
              onChange={(e) => set({ end_label: e.target.value as DocumentCard["end_label"] })}
            >
              {LABELS.map((l) => (
                <option key={l} value={l}>
                  {l.charAt(0).toUpperCase() + l.slice(1)}
                </option>
              ))}
            </Select>
          </div>
          <div className="flex-1">
            <Field
              id={id("end")}
              label="Date"
              type="date"
              value={form.end_date}
              onChange={(e) => set({ end_date: e.target.value })}
            />
          </div>
        </div>
        <Field
          id={id("start")}
          label="Started"
          type="date"
          value={form.start_date}
          onChange={(e) => set({ start_date: e.target.value })}
        />
      </div>
      <div className="space-y-1">
        <label htmlFor={id("summary")} className="block text-sm font-medium text-slate-700">
          Summary
        </label>
        <textarea
          id={id("summary")}
          rows={2}
          maxLength={600}
          className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          value={form.summary}
          onChange={(e) => set({ summary: e.target.value })}
        />
      </div>
      <div className="space-y-2">
        <p className="text-sm font-medium text-slate-700">Other details</p>
        {form.details.map((d, n) => (
          <div key={n} className="flex gap-2">
            <input
              aria-label="Detail"
              className="w-40 rounded-lg border border-slate-300 px-2 py-1 text-sm"
              value={d.label}
              onChange={(e) =>
                set({
                  details: form.details.map((x, i) =>
                    i === n ? { ...x, label: e.target.value } : x,
                  ),
                })
              }
            />
            <input
              aria-label="Value"
              className="flex-1 rounded-lg border border-slate-300 px-2 py-1 text-sm"
              value={d.value}
              onChange={(e) =>
                set({
                  details: form.details.map((x, i) =>
                    i === n ? { ...x, value: e.target.value } : x,
                  ),
                })
              }
            />
            <button
              type="button"
              className="text-sm text-red-600 hover:underline"
              onClick={() => set({ details: form.details.filter((_, i) => i !== n) })}
            >
              Remove
            </button>
          </div>
        ))}
        {form.details.length < 8 && (
          <button
            type="button"
            className="text-sm text-indigo-600 hover:underline"
            onClick={() => set({ details: [...form.details, { label: "", value: "" }] })}
          >
            + Add a detail
          </button>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={save.isPending || !form.title.trim()}>
          {card.status === "confirmed" ? "Save" : "Looks right: confirm"}
        </Button>
        {card.status !== "dismissed" && (
          <Button
            type="button"
            variant="secondary"
            disabled={dismiss.isPending}
            onClick={() => dismiss.mutate()}
          >
            Not a key document
          </Button>
        )}
        <Button
          type="button"
          variant="secondary"
          disabled={reread.isPending}
          onClick={() => reread.mutate()}
        >
          {reread.isSuccess ? "Reading again…" : "Read it again"}
        </Button>
        <button
          type="button"
          className="text-sm text-indigo-600 hover:underline"
          onClick={() => void openFile(card)}
        >
          Open the document
        </button>
      </div>
      <ErrorText error={save.error ?? dismiss.error ?? reread.error} />
    </form>
  );
}

function Summary({ card }: { card: DocumentCard }) {
  const bits = [card.provider, card.reference && `ref ${card.reference}`].filter(Boolean);
  return (
    <div>
      <p className="font-medium text-slate-900">{card.title}</p>
      <p className="text-sm text-slate-600">
        {bits.join(" · ")}
        {card.end_date && (
          <>
            {bits.length > 0 && " · "}
            <span className="font-medium text-slate-800">
              {card.end_label} {niceDate(card.end_date)}
            </span>
            {card.has_reminder && <span className="text-xs text-slate-500"> (reminder set)</span>}
          </>
        )}
      </p>
      {card.summary && <p className="mt-1 text-sm text-slate-600">{card.summary}</p>}
      {card.details.length > 0 && (
        <p className="mt-1 text-xs text-slate-500">
          {card.details.map((d) => `${d.label}: ${d.value}`).join(" · ")}
        </p>
      )}
      <p className="mt-1 text-xs text-slate-400">{card.filename}</p>
    </div>
  );
}

function ConfirmedCard({ card, canChange }: { card: DocumentCard; canChange: boolean }) {
  const [editing, setEditing] = useState(false);
  return (
    <li className="rounded-lg border border-slate-200 p-3" data-testid="document-card">
      {editing ? (
        <CardForm card={card} onDone={() => setEditing(false)} />
      ) : (
        <div className="flex items-start justify-between gap-3">
          <Summary card={card} />
          {canChange && (
            <button
              type="button"
              className="shrink-0 text-sm text-indigo-600 hover:underline"
              onClick={() => setEditing(true)}
            >
              Edit
            </button>
          )}
        </div>
      )}
    </li>
  );
}

/** Knowledge > Documents: the key details of the family's documents. */
export default function DocumentCardsSection() {
  const cards = useQuery({ queryKey: ["documents", "cards"], queryFn: jarvis.documentCards });
  const [showOthers, setShowOthers] = useState(false);
  const all = cards.data?.cards ?? [];
  const canChange = Boolean(cards.data?.can_change);
  const toCheck = all.filter((c) => c.status === "suggested");
  const confirmed = all.filter((c) => c.status === "confirmed");
  const others = all.filter((c) => c.status === "dismissed");

  if (cards.isPending) return <Spinner />;
  return (
    <div className="space-y-6">
      {all.length === 0 && (
        <Card>
          <p className="text-sm text-slate-600">
            No documents yet. Connect your file share (Settings → Connections) and Jarvis reads each
            new document once, then suggests a card with its key details for you to check.
          </p>
        </Card>
      )}
      {canChange && toCheck.length > 0 && (
        <Card title={`Check these (${toCheck.length})`}>
          <p className="mb-4 text-sm text-slate-600">
            Jarvis read these documents and filled in the key details. Correct anything that's wrong
            and confirm: confirmed dates get a reminder two weeks before and show on This week.
          </p>
          <ul className="space-y-6">
            {toCheck.map((c) => (
              <li
                key={c.id}
                className="border-t border-slate-100 pt-4 first:border-0 first:pt-0"
                data-testid="card-to-check"
              >
                <p className="mb-2 text-xs text-slate-500">{c.filename}</p>
                <CardForm card={c} />
              </li>
            ))}
          </ul>
        </Card>
      )}
      {confirmed.length > 0 && (
        <Card title="Documents">
          <ul className="space-y-3">
            {confirmed.map((c) => (
              <ConfirmedCard key={c.id} card={c} canChange={canChange} />
            ))}
          </ul>
        </Card>
      )}
      {canChange && others.length > 0 && (
        <div>
          <button
            type="button"
            className="text-sm text-slate-600 hover:underline"
            onClick={() => setShowOthers((v) => !v)}
          >
            {showOthers ? "Hide" : "Show"} documents that aren't key ones ({others.length})
          </button>
          {showOthers && (
            <ul className="mt-3 space-y-3">
              {others.map((c) => (
                <li key={c.id} className="rounded-lg border border-slate-200 p-3">
                  <CardForm card={c} />
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <ErrorText error={cards.error} />
    </div>
  );
}
