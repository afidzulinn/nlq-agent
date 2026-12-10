/// <reference types="vitest" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the UI calls /api on its own origin and Vite forwards it to the backend.
// The optional API_KEY is added here, so it never ends up in the browser bundle.
const backend = process.env.BACKEND_URL ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: backend,
        changeOrigin: true,
        headers: process.env.API_KEY ? { "X-API-Key": process.env.API_KEY } : {},
      },
    },
  },
  test: { environment: "node" },
});
