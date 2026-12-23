// The page is built into the Python package (duplex_voice/web), which the server gives out as it is.
// `npm run dev` serves it from here instead, and passes what it asks of the server on to one that is running:
//   DUPLEX_SERVER=http://127.0.0.1:8798 npm run dev
import react from "@vitejs/plugin-react";
import { cpSync, createReadStream, existsSync, statSync } from "node:fs";
import type { IncomingMessage, ServerResponse } from "node:http";
import { extname, join, normalize, resolve } from "node:path";
import { build, defineConfig, type Plugin } from "vite";

const server = process.env.DUPLEX_SERVER ?? "http://127.0.0.1:8787";

// The pages shown in the conversation's frame lie in the Python package, which reads their definitions
// (duplex_voice/pages): given out beside the app's page as they are, at pages/.
const PAGES = resolve(import.meta.dirname, "../duplex_voice/pages");
const TYPES: Record<string, string> = { ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".json": "application/json", ".css": "text/css; charset=utf-8" };

// What any page may load besides its own files (pages.py, LIB): three.js, the core alone, as a script that sets the
// global THREE. A frame without an origin of its own (the app's own pages are shown in one) is given scripts as
// they are, and modules only where the server allows any origin to read them: so not a module.
const three = (out: string) =>
  build({
    configFile: false,
    logLevel: "warn",
    build: {
      lib: { entry: resolve(import.meta.dirname, "node_modules/three/build/three.module.js"), formats: ["iife"], name: "THREE", fileName: () => "three.js" },
      outDir: out,
      emptyOutDir: false,
      copyPublicDir: false,
    },
  });

const pages = (): Plugin => ({
  name: "pages",
  configureServer(dev) {
    const lib = resolve(import.meta.dirname, "node_modules/.cache/pages-lib");
    let built: Promise<unknown> | undefined;
    const give = async (request: IncomingMessage, response: ServerResponse, next: () => void) => {
      const path = normalize(decodeURIComponent((request.url ?? "/").split("?")[0]!));
      let file = join(PAGES, path.endsWith("/") ? `${path}index.html` : path);
      if (path === "/lib/three.js") {
        // Built once each time this server runs: what it gives out is what a build would, whatever was there before.
        file = join(lib, "three.js");
        await (built ??= three(lib).catch((error: unknown) => {
          built = undefined;
          throw error;
        }));
      }
      if (!file.startsWith(path === "/lib/three.js" ? lib : PAGES) || !existsSync(file) || !statSync(file).isFile()) return next();
      response.setHeader("Content-Type", TYPES[extname(file)] ?? "application/octet-stream");
      response.setHeader("Cache-Control", "no-cache");
      createReadStream(file).pipe(response);
    };
    dev.middlewares.use("/pages", (request, response, next) => void give(request, response, next).catch(next));
  },
  async writeBundle() {
    const out = resolve(import.meta.dirname, "../duplex_voice/web/pages");
    cpSync(PAGES, out, { recursive: true });
    await three(join(out, "lib"));
  },
});

// What the page as built may load and reach (index.html says only what its frame may hold, which is all a page
// served from here while it is worked on can keep to): its own files, and nothing sent anywhere but where it came
// from. (What a script that got into the page could still do is take the whole page somewhere else, with what it
// read in the address: no policy holds a page where it is.) Whoever gives the page out adds to 'self' what it is set up to reach besides (server.py, build_page.sh).
const POLICY = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self'",
  "connect-src 'self'",
  "frame-src 'self'",
  "worker-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
].join("; ");

const policy = (): Plugin => ({
  name: "policy",
  apply: "build",
  transformIndexHtml(html) {
    const held = `content="frame-src 'self'"`;
    if (html.split(held).length !== 2) throw new Error("index.html does not say what its frame may hold");
    return html.replace(held, `content="${POLICY}"`);
  },
});

export default defineConfig({
  base: "./", // beside whatever address the page is put at (the server's root, a folder in a bucket)
  plugins: [react(), pages(), policy()],
  build: { outDir: "../duplex_voice/web", emptyOutDir: true },
  server: {
    proxy: { "/api": server, "/files": server, "/ws": { target: server, ws: true } },
  },
});
