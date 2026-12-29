import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import * as jarvis from "../services/jarvis";
import { Button, Card, ErrorText, Field } from "./ui";

/**
 * Screens in the house: a tablet or TV on the wall, signed in as the grown-up who adds it
 * (no password typed on it) and opening on the kitchen board: open /screen on it, then
 * type the code it shows here.
 */
export default function ScreensCard() {
  const queryClient = useQueryClient();
  const [code, setCode] = useState("");
  const [name, setName] = useState("Kitchen");
  const screens = useQuery({ queryKey: ["screens"], queryFn: jarvis.listScreens });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["screens"] });
  const add = useMutation({
    mutationFn: () => jarvis.addScreen(code.replace(/\s/g, ""), name.trim()),
    onSuccess: () => {
      setCode("");
      void refresh();
    },
  });
  const remove = useMutation({ mutationFn: jarvis.removeScreen, onSuccess: refresh });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (code.trim() && name.trim()) add.mutate();
  }

  const address = `${window.location.origin}/screen`;
  return (
    <Card title="Screens">
      <p className="mb-4 text-sm text-slate-600">
        A tablet or TV in the house (the kitchen iPad) that opens on the kitchen board: what's next,
        dinner, everyone's day, the family jobs and what's coming up, with the rest of Jarvis a tap
        away in the menu. It's signed in as you, so anyone at it can do what you can. On the screen,
        open <span className="font-medium text-slate-900">{address}</span>, then type the code it
        shows here. Removing a screen signs it out at once.
      </p>
      <form className="flex flex-wrap items-end gap-3" onSubmit={onSubmit}>
        <div className="w-36">
          <Field
            id="screen-code"
            label="Code on the screen"
            inputMode="numeric"
            autoComplete="off"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            placeholder="482 915"
          />
        </div>
        <div className="w-48">
          <Field
            id="screen-name"
            label="Call it"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </div>
        <Button type="submit" disabled={add.isPending || !code.trim() || !name.trim()}>
          {add.isPending ? "Adding…" : "Add screen"}
        </Button>
      </form>
      {add.isSuccess && (
        <p role="status" className="mt-2 text-sm text-green-700">
          Added “{add.data.name}”. It opens the kitchen board in a few seconds.
        </p>
      )}
      <ErrorText error={add.error ?? remove.error ?? screens.error} />
      {(screens.data ?? []).length > 0 && (
        <ul className="mt-4 divide-y divide-slate-100 border-t border-slate-100">
          {screens.data?.map((s) => (
            <li key={s.id} className="flex items-center justify-between gap-3 py-2 text-sm">
              <span>
                <span className="font-medium text-slate-900">{s.name}</span>
                <span className="text-slate-500">
                  {" "}
                  · added by {s.added_by}
                  {s.last_seen_at
                    ? ` · last seen ${new Date(s.last_seen_at).toLocaleString("en-GB", { dateStyle: "short", timeStyle: "short" })}`
                    : " · waiting for the screen"}
                </span>
              </span>
              <Button
                variant="secondary"
                disabled={remove.isPending}
                onClick={() => remove.mutate(s.id)}
                aria-label={`Remove ${s.name}`}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
