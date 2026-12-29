import { QueryClient } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";

import App from "./App";
import AppProviders from "./AppProviders";
import "./index.css";
import { applyAppearance, savedAppearance } from "./services/theme";

// The last theme this browser used, until the account says (no white flash in dark).
applyAppearance(savedAppearance());

const queryClient = new QueryClient();

const root = document.getElementById("root");
if (!root) {
  throw new Error("Root element #root not found");
}

createRoot(root).render(
  <StrictMode>
    <AppProviders client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </AppProviders>
  </StrictMode>,
);
