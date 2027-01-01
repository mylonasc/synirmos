import { fileURLToPath, URL } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const studio = fileURLToPath(new URL("../../kg-onto-studio-full/frontend", import.meta.url));

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { "@studio-graph": `${studio}/src/features/graph` },
    // Resolve shared renderer dependencies in this app, also when Studio has no node_modules.
    dedupe: ["react", "react-dom", "lucide-react", "clsx", "tailwind-merge"],
  },
  server: {
    host: "127.0.0.1",
    port: 5191,
    strictPort: true,
    fs: { allow: [fileURLToPath(new URL(".", import.meta.url)), `${studio}/src`] },
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8791",
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on("proxyReq", (request) => {
            if (
              ["http://127.0.0.1:5191", "http://localhost:5191"].includes(
                String(request.getHeader("origin")),
              )
            ) {
              request.setHeader("origin", "http://127.0.0.1:8791");
            }
          });
        },
      },
    },
  },
  test: { environment: "jsdom", include: ["src/**/*.test.{ts,tsx}"] },
});
