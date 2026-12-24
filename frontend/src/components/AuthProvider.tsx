import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";

import { refreshAccessToken, setSessionExpiredHandler } from "../services/api";
import * as jarvis from "../services/jarvis";
import { AuthContext, type AuthState, type AuthStatus } from "../stores/auth";
import type { Me, TenantType } from "../types/api";

export default function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [me, setMe] = useState<Me | null>(null);

  const reload = useCallback(async () => {
    const next = await jarvis.getMe();
    setMe(next);
    setStatus("authenticated");
  }, []);

  const resetToAnonymous = useCallback(() => {
    // Drop every cached response so nothing from this session can be shown to the next.
    queryClient.clear();
    setMe(null);
    setStatus("anonymous");
  }, [queryClient]);

  useEffect(() => {
    setSessionExpiredHandler(resetToAnonymous);
    // Restore a session from the httpOnly refresh cookie, if there is one.
    void (async () => {
      if (await refreshAccessToken()) {
        try {
          await reload();
          return;
        } catch {
          // fall through to anonymous
        }
      }
      resetToAnonymous();
    })();
    return () => setSessionExpiredHandler(null);
  }, [reload, resetToAnonymous]);

  const value = useMemo<AuthState>(() => {
    const activeMembership =
      me?.memberships.find((m) => m.tenant_id === me.active_tenant_id) ?? null;
    return {
      status,
      me,
      activeMembership,
      signIn: async (identifier, password) => {
        await jarvis.login(identifier, password);
        queryClient.clear();
        await reload();
      },
      signOut: async () => {
        await jarvis.logout();
        resetToAnonymous();
      },
      register: async (email, password, displayName) => {
        await jarvis.register(email, password, displayName);
        await jarvis.login(email, password);
        await reload();
      },
      selectTenant: async (membershipId) => {
        await jarvis.switchTenant(membershipId);
        // Tenant data must never be served from another tenant's cache.
        queryClient.clear();
        await reload();
      },
      createTenant: async (name: string, tenantType: TenantType) => {
        await jarvis.createTenant(name, tenantType);
        queryClient.clear();
        await reload();
      },
      reload,
    };
  }, [status, me, queryClient, reload, resetToAnonymous]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
