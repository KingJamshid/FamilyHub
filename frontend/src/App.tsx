import type { ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router";

import { AnonymousOnly, RequireAuth, RequireTenant } from "./components/guards";
import Layout from "./components/Layout";
import { LoginPage, RegisterPage } from "./pages/AuthPages";
import ChatPage from "./pages/ChatPage";
import ChildrenPage from "./pages/ChildrenPage";
import DashboardPage from "./pages/DashboardPage";
import FamilyPage from "./pages/FamilyPage";
import InboxPage from "./pages/InboxPage";
import IntegrationsPage from "./pages/IntegrationsPage";
import { JoinPage, PairPage } from "./pages/JoinPages";
import MemoryPage from "./pages/MemoryPage";
import SelectTenantPage from "./pages/SelectTenantPage";
import SettingsPage from "./pages/SettingsPage";
import TasksPage from "./pages/TasksPage";
import WeekPage from "./pages/WeekPage";
import VaultsPage from "./pages/VaultsPage";

const tenantPage = (page: ReactNode) => <RequireTenant>{page}</RequireTenant>;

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
        <Route path="/memory" element={tenantPage(<MemoryPage />)} />
        <Route path="/children" element={tenantPage(<ChildrenPage />)} />
        <Route path="/family" element={tenantPage(<FamilyPage />)} />
        <Route path="/vaults" element={tenantPage(<VaultsPage />)} />
        <Route path="/integrations" element={tenantPage(<IntegrationsPage />)} />
        <Route path="/settings" element={tenantPage(<SettingsPage />)} />
      </Route>
      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  );
}
