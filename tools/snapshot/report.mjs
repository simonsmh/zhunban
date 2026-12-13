// Standalone, read-only view of the audited and dated historical comparison.
import { build } from "esbuild";
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { basename, join, resolve } from "node:path";

const output = process.argv[2];
if (!output?.endsWith(".html")) throw Error("使用 node tools/snapshot/report.mjs /输出目录/归因.html");
const dir = import.meta.dirname;
const web = resolve(dir, "../../frontend");
const raw = readFileSync(join(web, "src/data/contributions.json"));
if (createHash("sha256").update(raw).digest("hex") !==
    "ed4d5ed99d8e55fe4f26ad1c5207b1100c5f66a7766f909eb07c76748efcd86f") {
  throw Error("输入与逐日归因核账摘要不符，请重新复核。");
}
const { through, checks, periods } = JSON.parse(raw);
const styles = [join(web, "src/app/cross-sources.css"), join(dir, "report.css")]
  .map(path => readFileSync(path, "utf8")).join("\n");
const app = await build({
  entryPoints: [join(dir, "report.tsx")], absWorkingDir: web, nodePaths: [join(web, "node_modules")],
  bundle: true, minify: true, write: false, platform: "browser", format: "iife",
  jsx: "automatic", target: "es2022", tsconfig: join(web,"tsconfig.json"), legalComments: "inline",
  define: { "process.env.NODE_ENV": '"production"' },
});
const js = app.outputFiles[0].text.replace(/<\/script/gi, "<\\/script");
const digest = createHash("sha256").update(js).digest("base64");
const policy = `default-src 'none'; base-uri 'none'; form-action 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'sha256-${digest}'`;
const count = n => n.toLocaleString("zh-CN");
const fallback = ["full","validation","development","early","since2017"].map(id => {
  const {start,end,cross,base,diff} = periods[id].standard.total;
  return `<p><b>${start} 至 ${end}</b> · 扣费年化分别为 ${cross.annual_pct.toFixed(2)}% 和 ${base.annual_pct.toFixed(2)}%。
    累计收益差 ${diff.net_pp.toFixed(2)} 个百分点。</p>`;
}).join("");
const html = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="${policy}">
<title>准板 · 跨市场收益归因 · ${through}</title>
<style>${styles}</style>
</head>
<body>
<header><div class="frame"><b aria-hidden="true">板</b><strong>准板</strong><span>年化研究</span>
<time datetime="${through}">历史模拟 · 截至 ${through}</time></div></header>
<main class="frame"><h1>跨市场收益归因</h1>
<p>把沪深 300 的一半仓位换成标普 500 ETF 后，收益差来自哪只基金，发生在哪个时段？</p>
<div id="report"><div class="static">
<b>20 万元本金 · 常规费用 · 跨市场分散与股债金均衡</b>${fallback}
<p>使用启用 JavaScript 的新版浏览器，可以切换费用、拆分年份和导出明细。</p>
</div></div></main>
<footer class="frame"><span>已核对 ${count(checks.books)} 个账户 · ${count(checks.trades)} 笔模拟成交 · ${count(checks.navs)} 个净值点</span>
<span>离线归档 · 历史模拟无法保证未来收益</span></footer>
<script>${js}</script>
</body>
</html>`;
writeFileSync(output,html,{flag:"wx",mode:0o600});
console.log(basename(output),through,Buffer.byteLength(html),"bytes");
