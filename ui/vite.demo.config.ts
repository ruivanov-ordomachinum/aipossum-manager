import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Демо без сервера (ui/demo): `npx vite build -c vite.demo.config.ts` → ui/dist-demo, относительные пути — для GitHub Pages.
export default defineConfig({
  root: "demo",
  base: "./",
  plugins: [react()],
  build: { outDir: "../dist-demo", emptyOutDir: true },
});
