import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Built files are served by FastAPI from ../web/dist. In dev, /api is proxied to uvicorn.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../web/dist", emptyOutDir: true, sourcemap: false },
  server: { port: 5173, proxy: { "/api": "http://127.0.0.1:8765" } },
});
