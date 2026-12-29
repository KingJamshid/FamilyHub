import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Navigate, useNavigate } from "react-router";

import * as screen from "../services/screen";
import { useAuth } from "../stores/auth";

/*
 * A screen in the house signing in (/screen): it shows a code, a grown-up types it on
 * their phone (Settings > Family > Screens), and the screen is signed in as them, no
 * password typed on it. It then opens the kitchen board, with the whole app around it.
 */

function Pairing({ onReady }: { onReady: () => void }) {
  const { signInScreen } = useAuth();
  const [attempt, setAttempt] = useState(0);
  const pairing = useQuery({
    queryKey: ["screen", "pairing", attempt],
    queryFn: screen.startPairing,
    staleTime: Infinity,
    retry: true,
    retryDelay: 10_000,
  });
  const secret = pairing.data?.secret;
  useQuery({
    queryKey: ["screen", "claim", secret],
    queryFn: async () => {
      try {
        const status = await signInScreen(secret ?? "");
        if (status === "ready") onReady();
        return status;
      } catch (err) {
        if (err instanceof screen.ScreenSignedOut) setAttempt((a) => a + 1); // expired: new code
        throw err;
      }
    },
    enabled: Boolean(secret),
    refetchInterval: 3000,
    retry: false,
  });
  const code = pairing.data?.code ?? "";
  return (
    <div className="flex h-dvh flex-col items-center justify-center gap-[2.2em] bg-[#0e1326] p-[2em] text-center text-[#e2e8f0]">
      <span className="text-[2em] font-bold text-[#a5b4fc]">Jarvis</span>
      <span className="text-[1.8em] text-[#cbd5e1]">Add this screen to your family</span>
      <span
        className="text-[6.5em] font-bold tracking-[0.12em] text-[#f8fafc]"
        data-testid="screen-code"
      >
        {code ? `${code.slice(0, 3)} ${code.slice(3)}` : "··· ···"}
      </span>
      <span className="max-w-[42em] text-[1.3em] leading-relaxed text-[#94a3b8]">
        On a grown-up's phone or computer:{" "}
        <b className="text-[#e2e8f0]">Settings → Family → Screens</b>, then type this code and give
        the screen a name. The code changes every 10 minutes.
      </span>
      {pairing.isError && (
        <span className="text-[1.1em] text-[#fca5a5]">Can't reach Jarvis. Trying again…</span>
      )}
    </div>
  );
}

export default function ScreenPage() {
  const { status } = useAuth();
  const navigate = useNavigate();
  if (status === "authenticated") return <Navigate to="/dashboard" replace />;
  return (
    <div style={{ fontSize: "clamp(11px, 1.05vw, 26px)" }} className="font-sans">
      <Pairing
        onReady={() => {
          screen.markScreen();
          navigate("/dashboard", { replace: true });
        }}
      />
    </div>
  );
}
