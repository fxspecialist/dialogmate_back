// File: frontend/vite.config.ts
import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";

export default defineConfig({
  plugins: [svelte()],
  server: {
    host: true,
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        // Preserve the original Host header (e.g. demo.localhost:5173) for TenantSubdomainMiddleware.
        changeOrigin: false,
      },
    },
  },
});
