// Bundle existing frontend views against the local, read-only resource provider.
import { build } from "esbuild";
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { basename, join, resolve } from "node:path";
import { gzipSync } from "node:zlib";

const [input, output] = process.argv.slice(2);
if (!input || !output || !output.endsWith(".html")) {
  throw Error("使用 node tools/snapshot/build.mjs /私有目录/market.json /私有目录/preview.html");
}
const dir = import.meta.dirname;
const web = resolve(dir, "../../frontend");
const db = readFileSync(input);
const { routes, asof } = JSON.parse(db);
const session = routes["/api/session"];
if (!session.public_market || session.account || session.user || session.actions.length ||
    session.strategies.length || routes["/api/market/overview"].private_account ||
    !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(asof)) throw Error("请使用匿名只读导出文件");
const styles = join(web, ".next/static/chunks");
// All routes share the root layout. Follow Next's real cascade order, since
// the names of its content-hashed chunks can reorder on every build.
const page = readFileSync(join(web, ".next/server/app/index.html"), "utf8");
const sheets = [...page.matchAll(/<link\b[^>]*>/gi)]
  .map(([tag]) => /\brel="stylesheet"/i.test(tag) &&
    tag.match(/\bhref="\/_next\/static\/chunks\/([\w.-]+\.css)(?:\?[^"]*)?"/i)?.[1])
  .filter(Boolean);
if (!sheets.length) throw Error("未找到工作台样式，请检查前端构建");
const css = sheets.map(name => readFileSync(join(styles, name), "utf8")).join("\n") +
  "\n" + readFileSync(join(dir, "extra.css"), "utf8");
const app = await build({
  entryPoints: [join(dir, "main.tsx")], absWorkingDir: web,
  bundle: true, minify: true, write: false, platform: "browser", format: "iife",
  jsx: "automatic", legalComments: "inline", target: "es2022",
  define: { "process.env.NODE_ENV": '"production"' },
  nodePaths: [join(web, "node_modules")], tsconfig: join(web, "tsconfig.json"),
  plugins: [{
    name: "frozen-market",
    setup(b) {
      b.onResolve({filter: /^(next\/navigation|@\/components\/(MarketProvider|WorkspaceLink)|@\/lib\/(resource|api)|\.\/resource)$/},
        () => ({ path: join(dir, "local.tsx") }));
      b.onResolve({filter: /^@\/components\/Investing$/}, () => ({path: join(dir, "controls.tsx")}));
    },
  }],
});
const compressed = gzipSync(db, {level: 9}).toString("base64");
const code = app.outputFiles[0].text.replace(/<\/script/gi, "<\\/script");
const bootstrap = `(async () => {
  try {
    function archiveBytes(encoded) {
      if (typeof Uint8Array.fromBase64 === "function") return Uint8Array.fromBase64(encoded);
      // Older browsers with DecompressionStream can still open the same archive.
      // Avoid materializing an intermediate array with one entry for every byte.
      const data = atob(encoded);
      const bytes = new Uint8Array(data.length);
      for (let i = 0; i < data.length; i++) bytes[i] = data.charCodeAt(i);
      return bytes;
    }
    const bytes = archiveBytes("${compressed}");
    const raw = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    window.ARCHIVE = await new Response(raw).json();
    ${code}
  } catch (error) {
    document.getElementById("root").textContent = "无法打开此归档。请使用支持 gzip 解压的新版浏览器，确认文件完整。";
    console.error(error);
  }
})();`;
const digest = createHash("sha256").update(bootstrap).digest("base64");
const policy = `default-src 'none'; base-uri 'none'; form-action 'none'; connect-src 'none'; frame-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'sha256-${digest}'`;
const html = `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
  <meta name="referrer" content="no-referrer">
  <meta http-equiv="Content-Security-Policy" content="${policy}">
  <title>准板 · ${asof} 离线工作台</title>
  <style>${css}</style>
</head>
<body class="min-h-screen antialiased">
  <div id="root"><div class="panel locked">
    <h1>准板 · 离线工作台</h1>
    <p>正在读取本地行情和历史回测…</p>
    <noscript>请用启用 JavaScript 的浏览器打开此文件。</noscript>
  </div></div>
  <script>${bootstrap}</script>
</body></html>`;
writeFileSync(output, html, {flag: "wx", mode: 0o600});
console.log(basename(output), asof, Buffer.byteLength(html), "bytes");
