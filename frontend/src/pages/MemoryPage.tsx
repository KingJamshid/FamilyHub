import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { Button, Card, ErrorText, Field, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";
import type { MemoryItem } from "../types/api";

type Scope = "personal" | "family";

function scopeLabel(memory: MemoryItem): string {
  if (memory.scope === "family") return "Family";
  return memory.owner_name ? `${memory.owner_name} (private)` : "Private";
}

function MemoryRow({ memory, canShare }: { memory: MemoryItem; canShare: boolean }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [content, setContent] = useState(memory.content);
  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["memories"] });
  const save = useMutation({
    mutationFn: (changes: Parameters<typeof jarvis.updateMemory>[1]) =>
      jarvis.updateMemory(memory.id, changes),
    onSuccess: () => {
      setEditing(false);
      void invalidate();
    },
  });
  const remove = useMutation({
    mutationFn: () => jarvis.deleteMemory(memory.id),
    onSuccess: invalidate,
  });

  return (
    <li className="py-3" data-testid="memory-item">
      {editing ? (
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate({ content });
          }}
        >
          <input
            aria-label="Edit memory"
            className="flex-1 rounded-lg border border-slate-300 px-2 py-1 text-sm"
            value={content}
            onChange={(e) => setContent(e.target.value)}
          />
          <Button type="submit" disabled={save.isPending}>
            Save
          </Button>
          <Button type="button" variant="secondary" onClick={() => setEditing(false)}>
            Cancel
          </Button>
        </form>
      ) : (
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className="text-sm">{memory.content}</p>
            <p className="mt-0.5 text-xs text-slate-500">
              {scopeLabel(memory)} · {memory.memory_type} · updated{" "}
              {new Date(memory.updated_at).toLocaleDateString()}
              {!memory.has_embedding && " · keyword search only"}
            </p>
          </div>
          {memory.can_edit && (
            <div className="flex shrink-0 gap-2 text-sm">
              <button className="text-indigo-600 hover:underline" onClick={() => setEditing(true)}>
                Edit
              </button>
              {memory.scope === "personal" && canShare && (
                <button
                  className="text-indigo-600 hover:underline"
                  onClick={() => save.mutate({ scope: "family" })}
                >
                  Share with family
                </button>
              )}
              <button className="text-red-600 hover:underline" onClick={() => remove.mutate()}>
                Forget
              </button>
            </div>
          )}
        </div>
      )}
      <ErrorText error={save.error ?? remove.error} />
    </li>
  );
}

function Memories() {
  const { activeMembership, can } = useAuth();
  const queryClient = useQueryClient();
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<"" | Scope>("");
  const [content, setContent] = useState("");
  const [scope, setScope] = useState<Scope>("personal");
  const canFamily = can("memory.family.write");
  const memories = useQuery({
    queryKey: ["memories", activeMembership?.tenant_id, query, filter],
    queryFn: () => jarvis.listMemories(query || undefined, filter || undefined),
  });
  const create = useMutation({
    mutationFn: () => jarvis.createMemory(content, scope),
    onSuccess: () => {
      setContent("");
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (content.trim().length >= 3) create.mutate();
  }

  return (
    <Card title="What Jarvis remembers">
      <form className="mb-4 flex flex-wrap gap-2" onSubmit={onSubmit}>
        <input
          aria-label="New memory"
          className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
          placeholder="e.g. Bins go out on Tuesday nights"
          value={content}
          onChange={(e) => setContent(e.target.value)}
        />
        {canFamily && (
          <select
            aria-label="Who can see it"
            className="rounded-lg border border-slate-300 bg-white px-2 text-sm"
            value={scope}
            onChange={(e) => setScope(e.target.value as Scope)}
          >
            <option value="personal">Only me</option>
            <option value="family">Whole family</option>
          </select>
        )}
        <Button type="submit" disabled={create.isPending || content.trim().length < 3}>
          Remember
        </Button>
      </form>
      <ErrorText error={create.error} />
      <div className="mb-2 flex flex-wrap gap-2 text-sm">
        <input
          aria-label="Search memories"
          className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-1.5"
          placeholder="Search…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <select
          aria-label="Filter"
          className="rounded-lg border border-slate-300 bg-white px-2"
          value={filter}
          onChange={(e) => setFilter(e.target.value as "" | Scope)}
        >
          <option value="">All</option>
          <option value="personal">Private</option>
          <option value="family">Family</option>
        </select>
      </div>
      {memories.isPending && <Spinner />}
      <ErrorText error={memories.error} />
      {memories.data?.length === 0 && (
        <p className="text-sm text-slate-500">Nothing yet. Tell Jarvis “Remember that…” in chat.</p>
      )}
      <ul className="divide-y divide-slate-100">
        {memories.data?.map((m) => (
          <MemoryRow key={m.id} memory={m} canShare={canFamily} />
        ))}
      </ul>
    </Card>
  );
}

function Facts() {
  const { activeMembership, can } = useAuth();
  const queryClient = useQueryClient();
  const [subject, setSubject] = useState("");
  const [attribute, setAttribute] = useState("");
  const [value, setValue] = useState("");
  const canFamily = can("memory.family.write");
  const facts = useQuery({
    queryKey: ["facts", activeMembership?.tenant_id],
    queryFn: () => jarvis.listFacts(),
  });
  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["facts"] });
  const create = useMutation({
    mutationFn: () =>
      jarvis.createFact({ subject, attribute, value, scope: canFamily ? "family" : "personal" }),
    onSuccess: () => {
      setSubject("");
      setAttribute("");
      setValue("");
      void invalidate();
    },
  });
  const remove = useMutation({ mutationFn: jarvis.deleteFact, onSuccess: invalidate });

  return (
    <Card title="Household facts">
      <p className="mb-3 text-sm text-slate-500">
        Exact details Jarvis should never get wrong: renewal dates, registration numbers, policy
        details.
      </p>
      <form
        className="mb-4 grid gap-2 sm:grid-cols-[1fr_1fr_1fr_auto] sm:items-end"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
      >
        <Field
          id="fact_subject"
          label="About"
          placeholder="Nissan Leaf"
          value={subject}
          onChange={(e) => setSubject(e.target.value)}
          required
        />
        <Field
          id="fact_attribute"
          label="Detail"
          placeholder="Insurance renewal"
          value={attribute}
          onChange={(e) => setAttribute(e.target.value)}
          required
        />
        <Field
          id="fact_value"
          label="Value"
          placeholder="14 March"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          required
        />
        <Button type="submit" disabled={create.isPending}>
          Add
        </Button>
      </form>
      <ErrorText error={create.error ?? remove.error} />
      <ul className="divide-y divide-slate-100 text-sm">
        {facts.data?.map((f) => (
          <li key={f.id} className="flex items-center justify-between py-2">
            <span>
              <b>{f.subject}</b> · {f.attribute}: {f.value}
              <span className="ml-2 text-xs text-slate-400">
                {f.scope === "family" ? "family" : "private"}
              </span>
            </span>
            {f.can_edit && (
              <button className="text-red-600 hover:underline" onClick={() => remove.mutate(f.id)}>
                Remove
              </button>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}

/** Knowledge > Memory: memories and household facts. */
export default function MemorySection() {
  return (
    <div className="space-y-6">
      <Memories />
      <Facts />
    </div>
  );
}
