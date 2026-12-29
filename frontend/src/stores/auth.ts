import { createContext, useContext } from "react";

import type { Me, Membership, MyMembership, TenantType } from "../types/api";

export type AuthStatus = "loading" | "anonymous" | "authenticated";

export interface AuthState {
  status: AuthStatus;
  me: Me | null;
  activeMembership: Membership | null;
  /** The caller's role in the active tenant. Used only to tailor the UI. */
  membership: MyMembership | null;
  can: (permission: string) => boolean;
  signIn: (identifier: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  register: (email: string, password: string, displayName: string) => Promise<void>;
  pairDevice: (code: string, deviceName: string, pin?: string) => Promise<void>;
  /** A screen in the house, polling with its pairing secret: signed in once approved. */
  signInScreen: (secret: string) => Promise<"waiting" | "ready">;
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
