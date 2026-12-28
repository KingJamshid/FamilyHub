import { useSearchParams } from "react-router";

import MemorySection from "./MemoryPage";
import VaultsSection from "./VaultsPage";

const SECTIONS = [
  {
    key: "memory",
    label: "Memory",
    about:
      "What Jarvis should remember: notes and preferences, and exact household facts (dates, numbers, references).",
  },
  {
    key: "vaults",
    label: "Vaults",
    about: "Your files: documents Jarvis can search and quote from.",
  },
] as const;
type Section = (typeof SECTIONS)[number]["key"];

/** What Jarvis knows: memories and facts, and the files in the vaults. */
export default function KnowledgePage() {
  const [params, setParams] = useSearchParams();
  const wanted = params.get("section");
  const current = SECTIONS.find((s) => s.key === wanted) ?? SECTIONS[0];

  function choose(key: Section) {
    setParams({ section: key }, { replace: true });
  }

  return (
    <div className="space-y-6">
      <div className="space-y-3">
        <h1 className="text-2xl font-semibold text-slate-900">Knowledge</h1>
        <div className="flex flex-wrap gap-2" role="tablist" aria-label="Knowledge sections">
          {SECTIONS.map((s) => (
            <button
              key={s.key}
              role="tab"
              aria-selected={current.key === s.key}
              onClick={() => choose(s.key)}
              className={`rounded-full px-4 py-1.5 text-sm ${
                current.key === s.key
                  ? "bg-slate-900 text-white"
                  : "bg-slate-100 text-slate-700 hover:bg-slate-200"
              }`}
            >
              {s.label}
            </button>
          ))}
        </div>
        <p className="text-sm text-slate-600">{current.about}</p>
      </div>
      {current.key === "memory" ? <MemorySection /> : <VaultsSection />}
    </div>
  );
}
