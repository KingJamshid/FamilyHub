import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import type { FamilyProfile } from "../types/api";
import { Button, Card, ErrorText, Field, Spinner } from "./ui";

/** What the family is like, so Inbox suggestions are only what applies (parents). */
export default function FamilyProfileCard() {
  const profile = useQuery({ queryKey: ["inbox", "profile"], queryFn: jarvis.familyProfile });
  return (
    <Card title="About the family">
      <p className="mb-4 text-sm text-slate-600">
        School and club messages often cover several year groups, teams and activities. Say briefly
        what applies to each person, and Jarvis only suggests those parts (for example “Year 7 at
        Hampton High; netball, swimming”).
      </p>
      {profile.data ? <ProfileForm initial={profile.data} /> : <Spinner />}
      <ErrorText error={profile.error} />
    </Card>
  );
}

function ProfileForm({ initial }: { initial: FamilyProfile }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<FamilyProfile>(initial);
  const [saved, setSaved] = useState(false);
  const save = useMutation({
    mutationFn: jarvis.setFamilyProfile,
    onSuccess: (data) => {
      queryClient.setQueryData(["inbox", "profile"], data);
      setSaved(true);
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    save.mutate(draft);
  }

  function setAbout(index: number, about: string) {
    setSaved(false);
    setDraft((d) => ({
      ...d,
      people: d.people.map((p, i) => (i === index ? { ...p, about } : p)),
    }));
  }

  return (
    <form className="space-y-3" onSubmit={onSubmit}>
      {draft.people.map((p, i) => (
        <Field
          key={p.name}
          id={`about-${i}`}
          label={p.name}
          placeholder="Year group, school, clubs and activities"
          maxLength={300}
          value={p.about}
          onChange={(e) => setAbout(i, e.target.value)}
        />
      ))}
      <Field
        id="about-notes"
        label="Anything else"
        placeholder="e.g. ignore messages for the junior school"
        maxLength={1000}
        value={draft.notes}
        onChange={(e) => {
          setSaved(false);
          setDraft({ ...draft, notes: e.target.value });
        }}
      />
      <ErrorText error={save.error} />
      <div className="flex items-center gap-3">
        <Button type="submit" disabled={save.isPending}>
          Save
        </Button>
        {saved && <span className="text-sm text-green-700">Saved.</span>}
      </div>
    </form>
  );
}
