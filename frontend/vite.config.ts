import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const apiTarget = process.env.JARVIS_API_URL ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    strictPort: true,
    // The browser only talks to the Vite origin; API calls are proxied so that
    // auth cookies stay first-party.
    proxy: {
      // ws: true also proxies the streaming chat WebSocket.
      "/api": { target: apiTarget, ws: true },
      "/health": apiTarget,
      "/ready": apiTarget,
      "/mcp": apiTarget, // Jarvis as an MCP server, for other AI apps
    },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["./src/test/setup.ts"],
  },
});
