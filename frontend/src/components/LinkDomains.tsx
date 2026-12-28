import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import { Button, Card, ErrorText, Field, Spinner } from "./ui";

/** The websites whose links in emails Jarvis may open (parents). */
export default function LinkDomainsCard() {
  const queryClient = useQueryClient();
  const domains = useQuery({ queryKey: ["inbox", "links"], queryFn: jarvis.linkDomains });
  const [adding, setAdding] = useState("");
  const save = useMutation({
    mutationFn: jarvis.setLinkDomains,
    onSuccess: (data) => {
      queryClient.setQueryData(["inbox", "links"], data);
      setAdding("");
    },
  });
  const list = domains.data?.domains ?? [];

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (adding.trim()) save.mutate([...list, adding.trim()]);
  }

  return (
    <Card title="Links Jarvis may open">
      <p className="mb-4 text-sm text-slate-600">
        Emails often link to the details (a team sheet, a newsletter, a letter). Jarvis opens links
        only to these websites, such as your school's, and never links that do something
        (unsubscribe, confirm, pay, sign in). It doesn't log in: a page that needs a login isn't
        read, and the suggestion says so.
      </p>
      {domains.isPending ? (
        <Spinner />
      ) : (
        <ul className="mb-4 space-y-2" aria-label="Websites">
          {list.length === 0 && (
            <li className="text-sm text-slate-500">None yet: Jarvis doesn't open links.</li>
          )}
          {list.map((d) => (
            <li key={d} className="flex items-center justify-between gap-3 text-sm">
              <span className="font-mono">{d}</span>
              <button
                type="button"
                className="text-red-600 hover:underline"
                aria-label={`Remove ${d}`}
                disabled={save.isPending}
                onClick={() => save.mutate(list.filter((x) => x !== d))}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      <form className="flex items-end gap-2" onSubmit={onSubmit}>
        <div className="flex-1">
          <Field
            id="link-domain"
            label="Add a website"
            placeholder="e.g. swps.org.uk"
            value={adding}
            onChange={(e) => setAdding(e.target.value)}
          />
        </div>
        <Button type="submit" disabled={save.isPending || !adding.trim()}>
          Add
        </Button>
      </form>
      <ErrorText error={domains.error ?? save.error} />
    </Card>
  );
}
