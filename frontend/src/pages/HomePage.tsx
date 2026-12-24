import { useQuery } from "@tanstack/react-query";

import { fetchHealth } from "../services/health";

export default function HomePage() {
  const health = useQuery({ queryKey: ["health"], queryFn: fetchHealth, retry: false });

  let apiStatus = "checking…";
  if (health.isSuccess) apiStatus = "online";
  if (health.isError) apiStatus = "unreachable";

  return (
    <main className="mx-auto max-w-2xl p-8 font-sans">
      <h1 className="text-3xl font-semibold">Jarvis</h1>
      <p className="mt-2 text-gray-600">Your family's assistant. Sign-in arrives in Phase 1.</p>
      <p className="mt-6 text-sm">
        API: <span data-testid="api-status">{apiStatus}</span>
      </p>
    </main>
  );
}
