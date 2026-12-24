import { Navigate, Route, Routes } from "react-router";

import { AnonymousOnly, RequireAuth, RequireTenant } from "./components/guards";
import Layout from "./components/Layout";
import { LoginPage, RegisterPage } from "./pages/AuthPages";
import DashboardPage from "./pages/DashboardPage";
import FamilyPage from "./pages/FamilyPage";
import SelectTenantPage from "./pages/SelectTenantPage";
import SettingsPage from "./pages/SettingsPage";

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
        element={
          <RequireAuth>
            <Layout />
          </RequireAuth>
        }
      >
        <Route path="/select-tenant" element={<SelectTenantPage />} />
        <Route
          path="/dashboard"
          element={
            <RequireTenant>
              <DashboardPage />
            </RequireTenant>
          }
        />
        <Route
          path="/family"
          element={
            <RequireTenant>
              <FamilyPage />
            </RequireTenant>
          }
        />
        <Route
          path="/settings"
          element={
            <RequireTenant>
              <SettingsPage />
            </RequireTenant>
          }
        />
      </Route>
      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  );
}
