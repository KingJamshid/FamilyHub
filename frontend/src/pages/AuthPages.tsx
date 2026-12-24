import { type FormEvent, useState } from "react";
import { Link } from "react-router";

import { Button, Card, ErrorText, Field } from "../components/ui";
import { useAuth } from "../stores/auth";

function AuthShell({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 font-sans">
      <div className="w-full max-w-sm space-y-6">
        <div className="text-center">
          <h1 className="text-3xl font-semibold text-indigo-700">Jarvis</h1>
          <p className="mt-1 text-sm text-slate-500">Your family's assistant</p>
        </div>
        <Card title={title}>{children}</Card>
      </div>
    </div>
  );
}

export function LoginPage() {
  const { signIn } = useAuth();
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await signIn(identifier, password);
      // AnonymousOnly redirects to wherever the user was headed.
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell title="Sign in">
      <form className="space-y-4" onSubmit={(e) => void onSubmit(e)}>
        <Field
          id="identifier"
          label="Email or username"
          autoComplete="username"
          value={identifier}
          onChange={(e) => setIdentifier(e.target.value)}
          required
        />
        <Field
          id="password"
          label="Password or PIN"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
        <ErrorText error={error} />
        <Button type="submit" className="w-full" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </Button>
      </form>
      <p className="mt-4 text-center text-sm text-slate-500">
        <Link className="text-indigo-600 hover:underline" to="/pair">
          I'm joining my family (child's device)
        </Link>
      </p>
      <p className="mt-2 text-center text-sm text-slate-500">
        New here?{" "}
        <Link className="text-indigo-600 hover:underline" to="/register">
          Create an account
        </Link>
      </p>
    </AuthShell>
  );
}

export function RegisterPage() {
  const { register } = useAuth();
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await register(email, password, displayName);
      // AnonymousOnly sends them on (to an invitation, if they came from one).
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell title="Create your account">
      <form className="space-y-4" onSubmit={(e) => void onSubmit(e)}>
        <Field
          id="display_name"
          label="Your name"
          autoComplete="name"
          value={displayName}
          onChange={(e) => setDisplayName(e.target.value)}
          required
        />
        <Field
          id="email"
          label="Email"
          type="email"
          autoComplete="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          required
        />
        <Field
          id="new_password"
          label="Password (at least 12 characters)"
          type="password"
          autoComplete="new-password"
          minLength={12}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
        <ErrorText error={error} />
        <Button type="submit" className="w-full" disabled={busy}>
          {busy ? "Creating account…" : "Create account"}
        </Button>
      </form>
      <p className="mt-4 text-center text-sm text-slate-500">
        Already have an account?{" "}
        <Link className="text-indigo-600 hover:underline" to="/login">
          Sign in
        </Link>
      </p>
    </AuthShell>
  );
}
