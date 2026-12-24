// Shapes returned by the Jarvis API (backend/app/api/schemas.py).

export interface ApiErrorBody {
  error: { code: string; message: string; details?: unknown };
}

export interface User {
  id: string;
  email: string | null;
  username: string | null;
  display_name: string;
  timezone: string;
  locale: string;
}

export interface Membership {
  membership_id: string;
  tenant_id: string;
  tenant_name: string;
  tenant_type: TenantType;
  role_key: string;
  role_name: string;
}

export interface Me {
  user: User;
  memberships: Membership[];
  active_tenant_id: string | null;
}

export type TenantType = "family" | "individual" | "couple" | "business";

export interface Tenant {
  id: string;
  name: string;
  slug: string;
  tenant_type: TenantType;
  timezone: string;
  locale: string;
  currency: string;
  assistant_name: string;
}

export interface Member {
  membership_id: string;
  user_id: string;
  display_name: string;
  email: string | null;
  role_id: string;
  role_key: string;
  role_name: string;
  is_owner: boolean;
  is_child: boolean;
  status: string;
  is_me: boolean;
}

export interface Role {
  id: string;
  key: string;
  display_name: string;
  description: string;
  is_system: boolean;
  is_owner: boolean;
  is_child: boolean;
  permissions: string[];
}

export interface Vault {
  id: string;
  name: string;
  vault_type: "personal" | "tenant" | "shared";
  visibility: string;
  is_mine: boolean;
  can_write: boolean;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}
