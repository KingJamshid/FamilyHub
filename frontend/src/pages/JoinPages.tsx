import { useMutation, useQuery } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";

import { Button, Card, ErrorText, Field, Spinner } from "../components/ui";
import * as jarvis from "../services/jarvis";
import { useAuth } from "../stores/auth";

/** /join?token=… — accept an invitation (sign in or register first). */
export function JoinPage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const { status, reload } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const preview = useQuery({
    queryKey: ["invitation-preview", token],
    queryFn: () => jarvis.previewInvitation(token),
    enabled: status === "authenticated" && token.length > 0,
    retry: false,
  });
  const accept = useMutation({
    mutationFn: () => jarvis.acceptInvitation(token),
    onSuccess: async () => {
      await reload();
      navigate("/dashboard");
    },
  });

  if (status === "loading") return <Spinner />;
  if (status === "anonymous") {
    return (
      <div className="mx-auto max-w-md p-8">
        <Card title="You've been invited to Jarvis">
          <p className="mb-4 text-sm text-slate-600">
            Sign in, or create an account with the email address the invitation was sent to.
          </p>
          <div className="flex gap-2">
            <Link to="/login" state={{ from: location }}>
              <Button>Sign in</Button>
            </Link>
            <Link to="/register" state={{ from: location }}>
              <Button variant="secondary">Create account</Button>
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-md">
      <Card title="Join">
        {preview.isPending && <Spinner />}
        <ErrorText error={preview.error} />
        {preview.data && (
          <div className="space-y-4">
            <p>
              <b>{preview.data.invited_by}</b> invited you to join <b>{preview.data.tenant_name}</b>{" "}
              as <b>{preview.data.role_name}</b>.
            </p>
            <ErrorText error={accept.error} />
            <Button disabled={accept.isPending} onClick={() => accept.mutate()}>
              Accept and join
            </Button>
          </div>
        )}
      </Card>
    </div>
  );
}

/** /pair?code=… — a child's device signs in with a code from their parent. */
export function PairPage() {
  const [params] = useSearchParams();
  const { pairDevice } = useAuth();
  const navigate = useNavigate();
  const [code, setCode] = useState(params.get("code") ?? "");
  const [deviceName, setDeviceName] = useState("My tablet");
  const [pin, setPin] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await pairDevice(code.trim(), deviceName, pin || undefined);
      navigate("/dashboard");
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 font-sans">
      <div className="w-full max-w-sm space-y-6">
        <div className="text-center">
          <h1 className="text-3xl font-semibold text-indigo-700">Jarvis</h1>
          <p className="mt-1 text-sm text-slate-500">I'm joining my family</p>
        </div>
        <Card title="Enter your code">
          <form className="space-y-4" onSubmit={(e) => void onSubmit(e)}>
            <Field
              id="pair_code"
              label="6-digit code from your parent"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="\d{6}"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
              required
            />
            <Field
              id="device_name"
              label="Name this device"
              value={deviceName}
              onChange={(e) => setDeviceName(e.target.value)}
              required
            />
            <Field
              id="pair_pin"
              label="Choose a PIN (4–8 numbers) for signing in later"
              inputMode="numeric"
              type="password"
              pattern="\d{4,8}"
              value={pin}
              onChange={(e) => setPin(e.target.value.replace(/\D/g, ""))}
            />
            <ErrorText error={error} />
            <Button type="submit" className="w-full" disabled={busy || code.length !== 6}>
              {busy ? "Joining…" : "Join"}
            </Button>
          </form>
        </Card>
        <p className="text-center text-sm text-slate-500">
          <Link className="text-indigo-600 hover:underline" to="/login">
            Back to sign in
          </Link>
        </p>
      </div>
    </div>
  );
}
