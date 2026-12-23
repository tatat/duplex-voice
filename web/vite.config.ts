// The page is built into the Python package (duplex_voice/web), which the server gives out as it is.
// `npm run dev` serves it from here instead, and passes what it asks of the server on to one that is running:
//   DUPLEX_SERVER=http://127.0.0.1:8798 npm run dev
import react from "@vitejs/plugin-react";
import { resolve } from "node:path";
import { build, defineConfig, type Plugin } from "vite";

const server = process.env.DUPLEX_SERVER ?? "http://127.0.0.1:8787";
// Where that server gives out the conversations' pages (its --pages-origin: by default, its next port).
const shelf = process.env.DUPLEX_PAGES ?? (() => {
  const at = new URL(server);
  at.port = String(Number(at.port) + 1);
  return at.origin;
})();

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

// What the page as built may load and reach: its own files, and nothing sent anywhere but where it came from; and
// no frame, until whoever gives the page out says where the conversations' pages are, and what else it is set up to
// reach (server.py, build_page.sh). (What a script that got into the page could still do is take the whole page
// somewhere else, with what it read in the address: no policy holds a page where it is.) Served from here while it
// is worked on, the page says only what its frame may hold.
const POLICY = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self'",
  "connect-src 'self'",
  "frame-src 'none'",
  "worker-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
].join("; ");

const policy = (): Plugin => ({
  name: "policy",
  transformIndexHtml(html, context) {
    const held = `content="frame-src 'none'"`;
    if (html.split(held).length !== 2) throw new Error("index.html does not say what its frame may hold");
    return html.replace(held, `content="${context.server ? `frame-src ${shelf}` : POLICY}"`);
  },
});

export default defineConfig({
  base: "./", // beside whatever address the page is put at (the server's root, a folder in a bucket)
  plugins: [react(), three(), policy()],
  build: { outDir: "../duplex_voice/web", emptyOutDir: true },
  server: {
    proxy: { "/api": server, "/files": server, "/ws": { target: server, ws: true } },
  },
});
