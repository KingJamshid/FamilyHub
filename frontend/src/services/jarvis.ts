import type {
  Me,
  Member,
  Role,
  Tenant,
  TenantType,
  TokenResponse,
  User,
  Vault,
} from "../types/api";
import { apiRequest, setAccessToken } from "./api";

export async function login(identifier: string, password: string): Promise<void> {
  const tokens = await apiRequest<TokenResponse>("/api/v1/auth/login", {
    method: "POST",
    body: { identifier, password },
    noRetry: true,
  });
  setAccessToken(tokens.access_token);
}

export function register(email: string, password: string, displayName: string): Promise<User> {
  return apiRequest<User>("/api/v1/auth/register", {
    method: "POST",
    body: { email, password, display_name: displayName },
    noRetry: true,
  });
}

export async function logout(): Promise<void> {
  try {
    await apiRequest<undefined>("/api/v1/auth/logout", { method: "POST", noRetry: true });
  } finally {
    setAccessToken(null);
  }
}

export const getMe = () => apiRequest<Me>("/api/v1/auth/me");

export const switchTenant = (membershipId: string) =>
  apiRequest<undefined>("/api/v1/auth/switch-tenant", {
    method: "POST",
    body: { membership_id: membershipId },
  });

export const createTenant = (name: string, tenantType: TenantType) =>
  apiRequest<{ tenant: Tenant; membership_id: string }>("/api/v1/tenants", {
    method: "POST",
    body: { name, tenant_type: tenantType },
  });

export const getCurrentTenant = () => apiRequest<Tenant>("/api/v1/tenants/current");
export const listMembers = () => apiRequest<Member[]>("/api/v1/tenants/current/members");
export const listRoles = () => apiRequest<Role[]>("/api/v1/roles");
export const listVaults = () => apiRequest<Vault[]>("/api/v1/vaults");

export const changeMemberRole = (membershipId: string, roleId: string) =>
  apiRequest<undefined>(`/api/v1/tenants/current/members/${encodeURIComponent(membershipId)}`, {
    method: "PATCH",
    body: { role_id: roleId },
  });
