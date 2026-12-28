import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5178,
    proxy: {
      "/api": "http://127.0.0.1:47890",
      "/ws": { target: "ws://127.0.0.1:47890", ws: true },
      "/files": "http://127.0.0.1:47890",
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        manualChunks(id) {
          // Keep the unminified transforms below esbuild's 1 MiB temp-file
          // threshold: Windows can deny removal of the transport file.
          if (id.includes("/three/build/three.core.js")) return "three-core";
          if (id.endsWith("/src/components/CreatorWorkbenchPane.tsx")) return "creator-workbench";
          if (id.includes("node_modules/three")) return "three-vendor";
          if (id.includes("node_modules/lucide-react")) return "lucide-vendor";
          if (id.includes("node_modules/react-dom") || id.includes("node_modules/react/")) return "react-vendor";
        },
      },
    },
  },
});
