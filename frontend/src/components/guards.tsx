import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";

import { savedKey } from "../services/screen";
import { useAuth } from "../stores/auth";
import { Spinner } from "./ui";

// Route guards only decide which screen to show. Every request is still authorised by the
// server; hiding a page here is a convenience, not a security control.

export function RequireAuth({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const location = useLocation();
  if (status === "loading") return <Spinner />;
  // A screen in the house (it keeps a screen key, not a person's sign-in), e.g. Safari
  // reopening the main address: back to its board, not a sign-in page.
  if (status === "anonymous" && savedKey()) return <Navigate to="/screen" replace />;
  if (status === "anonymous") return <Navigate to="/login" replace state={{ from: location }} />;
  return children;
}

export function RequireTenant({ children }: { children: ReactNode }) {
  const { activeMembership } = useAuth();
  if (!activeMembership) return <Navigate to="/select-tenant" replace />;
  return children;
}

export function AnonymousOnly({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const location = useLocation();
  if (status === "loading") return <Spinner />;
  if (status === "authenticated") {
    const from = (location.state as { from?: { pathname: string; search: string } } | null)?.from;
    return <Navigate to={from ? `${from.pathname}${from.search}` : "/dashboard"} replace />;
  }
  return children;
}
