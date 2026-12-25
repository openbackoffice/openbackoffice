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
