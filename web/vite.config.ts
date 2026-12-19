// The page is built into the Python package (duplex_voice/web), which the server gives out as it is.
// `npm run dev` serves it from here instead, and passes what it asks of the server on to one that is running:
//   DUPLEX_SERVER=http://127.0.0.1:8798 npm run dev
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const server = process.env.DUPLEX_SERVER ?? "http://127.0.0.1:8787";

export default defineConfig({
  base: "./", // beside whatever address the page is put at (the server's root, a folder in a bucket)
  plugins: [react()],
  build: { outDir: "../duplex_voice/web", emptyOutDir: true },
  server: {
    fs: { allow: [".."] }, // room.json lies in the Python package, which reads it too
    proxy: { "/api": server, "/files": server, "/ws": { target: server, ws: true } },
  },
});
