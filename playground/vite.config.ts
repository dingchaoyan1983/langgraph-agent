import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

// `lgagent serve` listens here by default; the page talks to it through this proxy, so there is no CORS to set up.
export default defineConfig(({ mode }) => {
  const engine = loadEnv(mode, process.cwd(), "LGAGENT_").LGAGENT_URL ?? "http://127.0.0.1:8000";
  return {
    plugins: [react()],
    server: {
      proxy: {
        "/health": engine,
        "/sessions": engine,
        "/mcp": engine,
        "/knowledge": engine,
        "/oauth": engine,
        "/transcribe": engine,
      },
    },
    test: { environment: "node", include: ["src/**/*.test.{ts,tsx}"] },
  };
});
