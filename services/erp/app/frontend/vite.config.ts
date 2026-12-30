import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  build: {
    rollupOptions: {
      output: {
        // What only changes with an upgrade, apart from what changes with every
        // release: a browser that has it does not fetch it again.
        manualChunks: {
          vendor: ["react", "react-dom", "react-router-dom", "@tanstack/react-query", "axios"],
        },
      },
    },
  },
  server: {
    // Docker Desktop on Windows doesn't forward host filesystem change events
    // into the container's bind mount, so chokidar's default (inotify-based)
    // watcher never fires and the dev server silently keeps serving stale
    // code after host edits. Polling works around that.
    watch: {
      usePolling: true,
    },
    proxy: {
      "/api": {
        target: process.env.VITE_API_URL ?? "http://localhost:8000",
        changeOrigin: true,
      },
      // User avatars + tenant logos are served by the backend's StaticFiles mount
      // (main.py) at /media/*. Without this, /media/... 404s through to Vite's own
      // SPA fallback (200 + index.html), so <img> tags fail to decode (naturalWidth 0)
      // even though the network tab shows a "successful" 200 — found via a real
      // avatar-upload test during Session 2.8.
      "/media": {
        target: process.env.VITE_API_URL ?? "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
});
