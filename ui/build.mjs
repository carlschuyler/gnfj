// Bundles the pages' scripts (ui/src) with esbuild, one file per page script.
//
//   node ui/build.mjs                 production: minified, each named by its content
//                                     (filters-<hash>.js), a .br and a .gz beside each, and
//                                     manifest.json mapping filters.js to its file
//   node ui/build.mjs --dev [--watch] development: plain names (filters.js), unminified, no
//                                     manifest; --watch rebuilds on every change
//   --outdir=DIR                      somewhere other than ui/dist
//
// The server serves a page's scripts by the manifest's names, cached by browsers for good, and
// the .br or .gz the browser takes; without a manifest, the plain names, checked each time.
// Libraries the pages load as they are (VENDOR) are copied in, named, compressed and listed the
// same way, so the pages load nothing from other sites.
import { build, context } from "esbuild";
import { createHash } from "node:crypto";
import { copyFileSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { brotliCompressSync, constants, gzipSync } from "node:zlib";

// The scripts pages load; the other modules in ui/src are bundled into those that import them.
const PAGES = ["admin", "columns", "drawer", "dropdowns", "filters", "folderdialog", "guest",
  "login", "myjobs", "preferences", "reload", "review", "sentdialog", "subtabs", "unsavedialog"];

// Served name -> the file in node_modules, already minified by its authors (package.json pins
// the version)
const VENDOR = { "htmx.js": "node_modules/htmx.org/dist/htmx.min.js" };

const args = process.argv.slice(2);
const dev = args.includes("--dev");
const watch = args.includes("--watch");
const outdir = args.find((a) => a.startsWith("--outdir="))?.slice("--outdir=".length) ?? "ui/dist";

const options = {
  entryPoints: PAGES.map((p) => `ui/src/${p}.ts`),
  bundle: true,
  format: "esm",
  target: "es2022",
  outdir,
  logLevel: "warning",
  ...(dev ? {} : {
    minify: true,
    entryNames: "[name]-[hash]",
    legalComments: "none",
    drop: ["debugger"],
    metafile: true,
  }),
};

rmSync(outdir, { recursive: true, force: true }); // no stale names or manifest left behind
mkdirSync(outdir, { recursive: true });

function compress(path) {
  const body = readFileSync(path);
  writeFileSync(`${path}.br`, brotliCompressSync(body, {
    params: { [constants.BROTLI_PARAM_QUALITY]: constants.BROTLI_MAX_QUALITY,
      [constants.BROTLI_PARAM_SIZE_HINT]: body.length },
  }));
  writeFileSync(`${path}.gz`, gzipSync(body, { level: 9 }));
}

if (dev) {
  for (const [name, from] of Object.entries(VENDOR)) copyFileSync(from, join(outdir, name));
}
if (watch) {
  await (await context(options)).watch();
} else {
  const result = await build(options);
  if (!dev) {
    const manifest = {};
    for (const [path, out] of Object.entries(result.metafile.outputs)) {
      const name = path.split("/").pop();
      if (out.entryPoint) manifest[out.entryPoint.split("/").pop().replace(/\.ts$/, ".js")] = name;
      compress(path);
    }
    for (const [name, from] of Object.entries(VENDOR)) {
      const body = readFileSync(from);
      const hash = createHash("sha256").update(body).digest("hex").slice(0, 8).toUpperCase();
      const named = name.replace(/\.js$/, `-${hash}.js`);
      writeFileSync(join(outdir, named), body);
      compress(join(outdir, named));
      manifest[name] = named;
    }
    writeFileSync(join(outdir, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
  }
  const files = readdirSync(outdir).filter((f) => f.endsWith(".js"));
  if (files.length < PAGES.length) throw new Error(`expected ${PAGES.length} scripts in ${outdir}`);
}
