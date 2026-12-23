// The page is built into the Python package (duplex_voice/web), which the server gives out as it is.
// `npm run dev` serves it from here instead, and passes what it asks of the server on to one that is running:
//   DUPLEX_SERVER=http://127.0.0.1:8798 npm run dev
import react from "@vitejs/plugin-react";
import { resolve } from "node:path";
import { build, defineConfig, type Plugin } from "vite";

const server = process.env.DUPLEX_SERVER ?? "http://127.0.0.1:8787";
// What any page shown in the conversation's frame may load besides its own files (pages.py, LIB): three.js, the core
// alone, as a script that sets the global THREE. Built beside the app's page, from where the server (or whoever
// keeps the pages) gives it out with them.
const three = (): Plugin => ({
  name: "three",
  async writeBundle() {
    await build({
      configFile: false,
      logLevel: "warn",
      build: {
        lib: { entry: resolve(import.meta.dirname, "node_modules/three/build/three.module.js"), formats: ["iife"], name: "THREE", fileName: () => "three.js" },
        outDir: resolve(import.meta.dirname, "../duplex_voice/web/lib"),
        emptyOutDir: false,
        copyPublicDir: false,
      },
    });
  },
});

export default defineConfig({
  base: "./", // beside whatever address the page is put at (the server's root, a folder in a bucket)
  plugins: [react(), three()],
  build: { outDir: "../duplex_voice/web", emptyOutDir: true },
  server: {
    proxy: { "/api": server, "/files": server, "/ws": { target: server, ws: true } },
  },
});
