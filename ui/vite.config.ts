import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// dev: CP на 127.0.0.1:8080 (dgx-cp serve). Прод: статику отдаёт CP (DGX_UI_DIR) за nginx :8443.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:8080", "/healthz": "http://127.0.0.1:8080" } },
});
