import { createContext, useContext } from "react";

import type { Me, Membership, TenantType } from "../types/api";

export type AuthStatus = "loading" | "anonymous" | "authenticated";

export interface AuthState {
  status: AuthStatus;
  me: Me | null;
  activeMembership: Membership | null;
  signIn: (identifier: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  register: (email: string, password: string, displayName: string) => Promise<void>;
  selectTenant: (membershipId: string) => Promise<void>;
  createTenant: (name: string, tenantType: TenantType) => Promise<void>;
  reload: () => Promise<void>;
}

export const AuthContext = createContext<AuthState | null>(null);

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}
