import { useState } from "react";

import * as jarvis from "../services/jarvis";
import { type Appearance, applyAppearance } from "../services/theme";
import { useAuth } from "../stores/auth";
import { ErrorText } from "./ui";

const CHOICES: { value: Appearance; label: string }[] = [
  { value: "system", label: "Match device" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

/** Light, dark or match the device: each person's own, on every device they use. */
export default function AppearanceChoice() {
  const { me, reload } = useAuth();
  const [chosen, setChosen] = useState<Appearance>(me?.user.appearance ?? "system");
  const [error, setError] = useState<unknown>(null);

  async function choose(value: Appearance) {
    setChosen(value);
    applyAppearance(value); // straight away; the account remembers it for other devices
    setError(null);
    try {
      await jarvis.setAppearance(value);
      await reload();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="space-y-2">
      <p id="appearance-label" className="text-base text-slate-900">
        Appearance <span className="text-sm text-slate-500">· just for you</span>
      </p>
      <div
        role="radiogroup"
        aria-labelledby="appearance-label"
        className="grid grid-cols-3 gap-1 rounded-xl bg-slate-100 p-1"
      >
        {CHOICES.map((c) => (
          <button
            key={c.value}
            type="button"
            role="radio"
            aria-checked={chosen === c.value}
            onClick={() => void choose(c.value)}
            className={`h-9 rounded-lg text-sm ${
              chosen === c.value
                ? "bg-white font-semibold text-slate-900 shadow-sm"
                : "font-medium text-slate-600"
            }`}
          >
            {c.label}
          </button>
        ))}
      </div>
      <ErrorText error={error} />
    </div>
  );
}
