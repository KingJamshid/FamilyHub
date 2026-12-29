import type { ReactNode } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router";

import { AnonymousOnly, RequireAuth, RequireTenant } from "./components/guards";
import Layout from "./components/Layout";
import { LoginPage, RegisterPage } from "./pages/AuthPages";
import ChatPage from "./pages/ChatPage";
import DashboardPage from "./pages/DashboardPage";
import InboxPage from "./pages/InboxPage";
import { JoinPage, PairPage } from "./pages/JoinPages";
import KnowledgePage from "./pages/KnowledgePage";
import MorePage from "./pages/MorePage";
import ScreenPage from "./pages/ScreenPage";
import SelectTenantPage from "./pages/SelectTenantPage";
import SettingsPage from "./pages/SettingsPage";
import TasksPage from "./pages/TasksPage";
import WeekPage from "./pages/WeekPage";

const tenantPage = (page: ReactNode) => <RequireTenant>{page}</RequireTenant>;

/** Old pages that are now Settings sections; keeps any query (e.g. ?microsoft=connected,
 * the Outlook and Google sign-in return links). */
function ToSettings({ section }: { section: string }) {
  const params = new URLSearchParams(useLocation().search);
  params.set("section", section);
  return <Navigate to={`/settings?${params.toString()}`} replace />;
}

export default function App() {
  return (
    <Routes>
      <Route
        path="/login"
        element={
          <AnonymousOnly>
            <LoginPage />
          </AnonymousOnly>
        }
      />
      <Route
        path="/register"
        element={
          <AnonymousOnly>
            <RegisterPage />
          </AnonymousOnly>
        }
      />
      <Route
        path="/pair"
        element={
          <AnonymousOnly>
            <PairPage />
          </AnonymousOnly>
        }
      />
      {/* A screen in the house: signed in as the family with its own key, no person. */}
      <Route path="/screen" element={<ScreenPage />} />
      {/* Handles its own signed-out state so the invitation link survives sign-in. */}
      <Route path="/join" element={<JoinPage />} />
      <Route
        element={
          <RequireAuth>
            <Layout />
          </RequireAuth>
        }
      >
        <Route path="/select-tenant" element={<SelectTenantPage />} />
        <Route path="/dashboard" element={tenantPage(<DashboardPage />)} />
        <Route path="/chat" element={tenantPage(<ChatPage />)} />
        <Route path="/tasks" element={tenantPage(<TasksPage />)} />
        <Route path="/week" element={tenantPage(<WeekPage />)} />
        <Route path="/inbox" element={tenantPage(<InboxPage />)} />
        <Route path="/knowledge" element={tenantPage(<KnowledgePage />)} />
        <Route path="/more" element={tenantPage(<MorePage />)} />
        {/* The kitchen board is the Kitchen's dashboard (older Home Screen icons). */}
        <Route path="/board" element={<Navigate to="/dashboard" replace />} />
        <Route path="/memory" element={<Navigate to="/knowledge?section=memory" replace />} />
        <Route path="/children" element={<Navigate to="/tasks" replace />} />
        <Route path="/family" element={<ToSettings section="family" />} />
        <Route path="/vaults" element={<Navigate to="/knowledge?section=vaults" replace />} />
        <Route path="/integrations" element={<ToSettings section="connections" />} />
        <Route path="/settings" element={tenantPage(<SettingsPage />)} />
      </Route>
      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  );
}
