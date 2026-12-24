import { type FormEvent, useState } from "react";
import { useNavigate } from "react-router";

import { Button, Card, ErrorText, Field, Select } from "../components/ui";
import { useAuth } from "../stores/auth";
import type { TenantType } from "../types/api";

const TYPES: { value: TenantType; label: string }[] = [
  { value: "family", label: "Family / household" },
  { value: "couple", label: "Couple" },
  { value: "individual", label: "Just me" },
  { value: "business", label: "Business" },
];

export default function SelectTenantPage() {
  const { me, selectTenant, createTenant } = useAuth();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [tenantType, setTenantType] = useState<TenantType>("family");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      navigate("/dashboard");
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  function onCreate(event: FormEvent) {
    event.preventDefault();
    void run(() => createTenant(name, tenantType));
  }

  const memberships = me?.memberships ?? [];

  return (
    <div className="mx-auto max-w-xl space-y-6">
      <h1 className="text-2xl font-semibold">Choose where to work</h1>

      {memberships.length > 0 && (
        <Card title="Your families and organisations">
          <ul className="divide-y divide-slate-100">
            {memberships.map((m) => (
              <li key={m.membership_id} className="flex items-center justify-between py-3">
                <div>
                  <p className="font-medium">{m.tenant_name}</p>
                  <p className="text-sm text-slate-500">{m.role_name}</p>
                </div>
                <Button
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void run(() => selectTenant(m.membership_id))}
                >
                  Open
                </Button>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card title={memberships.length ? "Create another" : "Create your family"}>
        <form className="space-y-4" onSubmit={onCreate}>
          <Field
            id="tenant_name"
            label="Name"
            placeholder="e.g. The Smith Family"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
          />
          <Select
            id="tenant_type"
            label="Type"
            value={tenantType}
            onChange={(e) => setTenantType(e.target.value as TenantType)}
          >
            {TYPES.map((t) => (
              <option key={t.value} value={t.value}>
                {t.label}
              </option>
            ))}
          </Select>
          <ErrorText error={error} />
          <Button type="submit" disabled={busy}>
            Create
          </Button>
        </form>
      </Card>
    </div>
  );
}
