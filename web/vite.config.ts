// The page is built into the Python package (duplex_voice/web), which the server gives out as it is.
// `npm run dev` serves it from here instead, and passes what it asks of the server on to one that is running:
//   DUPLEX_SERVER=http://127.0.0.1:8798 npm run dev
import react from "@vitejs/plugin-react";
import { cpSync, createReadStream, existsSync, statSync } from "node:fs";
import { extname, join, normalize, resolve } from "node:path";
import { defineConfig, type Plugin } from "vite";

const server = process.env.DUPLEX_SERVER ?? "http://127.0.0.1:8787";

// The pages shown in the conversation's frame lie in the Python package, which reads their definitions
// (duplex_voice/pages): given out beside the app's page as they are, at pages/.
const PAGES = resolve(import.meta.dirname, "../duplex_voice/pages");
const TYPES: Record<string, string> = { ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".json": "application/json", ".css": "text/css; charset=utf-8" };
const pages = (): Plugin => ({
  name: "pages",
  configureServer(dev) {
    dev.middlewares.use("/pages", (request, response, next) => {
      const path = normalize(decodeURIComponent((request.url ?? "/").split("?")[0]!));
      const file = join(PAGES, path.endsWith("/") ? `${path}index.html` : path);
      if (!file.startsWith(PAGES) || !existsSync(file) || !statSync(file).isFile()) return next();
      response.setHeader("Content-Type", TYPES[extname(file)] ?? "application/octet-stream");
      response.setHeader("Cache-Control", "no-cache");
      createReadStream(file).pipe(response);
    });
  },
  writeBundle() {
    const out = resolve(import.meta.dirname, "../duplex_voice/web/pages");
    cpSync(PAGES, out, { recursive: true });
    // What a page written in a conversation may load besides its own files (pages.py, LIB): three.js, the core alone.
    for (const file of ["three.module.js", "three.core.js"]) cpSync(resolve(import.meta.dirname, "node_modules/three/build", file), join(out, "lib", file));
  },
});

export default defineConfig({
  base: "./", // beside whatever address the page is put at (the server's root, a folder in a bucket)
  plugins: [react(), pages()],
  build: { outDir: "../duplex_voice/web", emptyOutDir: true },
  server: {
    proxy: { "/api": server, "/files": server, "/ws": { target: server, ws: true } },
  },
});
