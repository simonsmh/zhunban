# 在本机生成离线工作台

生成一个可直接打开的 HTML 文件。它复用在线版的策略总览、ETF、年化研究、组合回测、市场情绪与快讯页面。在断网状态下可以切换基金、模型与区间、看图、下载已归档的 CSV。组合回测可在离线状态修改参数、按月追加、重算不同建仓月的结果和导出账本。还可用[复核账本](../../docs/lab.md#复核账本与续算)在本机读取完整 JSON，对账并续算到文件内最后一次核验收盘。AI 对照只展示导出时已核验的记录。快照不登录、不同步，也不接收提醒。原文链接仍需手动联网打开，数据的日期与生成时间可能不同。

## 导出公开行情与研究

先按[主说明](../../README.md)在可信本机启动准板，等待行情、图表和年化研究就绪。这里用仓库根目录运行命令。准备 Python 虚拟环境以及 Node.js 22。用单独的构建目录或在首次启动前构建前端，勿覆盖正在运行的生产构建。若已有同版本生产构建，可跳过前两行。

```bash
npm ci --prefix frontend
npm run build --prefix frontend
npm ci --prefix tools/snapshot
frontend/node_modules/.bin/tsc -p tools/snapshot/tsconfig.json --noEmit
PRIVATE_DIR="$(mktemp -d)"
backend/.venv/bin/python tools/snapshot/capture.py --port 3000 --output "$PRIVATE_DIR/market.json"
node tools/snapshot/build.mjs "$PRIVATE_DIR/market.json" "$PRIVATE_DIR/preview.html"
printf '%s\n' "$PRIVATE_DIR/preview.html"
```

使用支持 `DecompressionStream("gzip")` 并允许 JavaScript 的新版浏览器打开文件。归档页中的“资料与下载”提供明细入口，手机端可从“更多”打开。浏览器或文件管理器的静态预览可能不执行脚本。导出文件以私有权限创建，目标已存在时会停止。保留 HTML 即可查看，JSON 用于复核和重新打包。

## 可选的短线与补充研究

将以下参数按需加到 `capture.py`。重新导出请换新文件名。没有指定参数时仅导出匿名行情与共用研究。

- `--include-short` 使用全新的免登录工作台，要求离场参数保持系统默认值。会按当前内置方案对真实涨停池回放，并带上隔夜统计及明细。不会使用个人自选或持仓做回测。若当前归档没有有效样本，先补齐行情或略去此项。
- `--studies "$PRIVATE_DIR"` 读取[离线复核](../../docs/operations.md#离线复核)生成的一个或多个子目录 `cross`、`peer`、`execution` 和 `capital`。仅收录指定的 17 份 CSV，逐个核对固定报告、在线报告和 `studies.sha256.json`。若有差异请先核查原始归档、算法与运行环境。补充研究冻结在各自标明的日期，不随开盘或新交易日自动延长。

## 导出边界

- 只访问 `127.0.0.1` 上的指定端口，不跟随跳转。行情来自全新匿名会话，关闭公开行情的实例会拒绝生成。不要为导出而放开生产权限，可用同一份公开行情归档启动隔离的本机实例。
- 可选短线请求使用另一个全新客户端，结束时清除该客户端的 Cookie。文件排除访问令牌、个人持仓、账户、提醒订阅和回放会话编号。生成前后复查报告一致性，核对调仓和逐月入场的 CSV 行数。图表或报告在采集期间换版时需要重新导出。
- HTML 内嵌压缩行情、页面脚本与样式，内容安全策略限制脚本摘要并禁止联网请求。数据可被持有文件的人解压读取。只使用自己核验过的本机服务、研究目录和生成文件，遵守各数据源的使用与分发约定。

## 单独导出跨市场收益归因

[逐日归因说明](../../docs/contributions.md)提供复算命令。将复算的 `contributions.json` 与 `frontend/src/data/contributions.json` 对照。前端只随代码保存这份经过核对的汇总，不包含每日持仓和原始价格。安装前端与本目录的锁定依赖后，在仓库根目录运行以下命令。

```sh
node tools/snapshot/report.mjs "$OUTPUT/准板收益归因.html"
```

生成器会核对输入文件摘要。浏览器可直接离线打开，选择建仓区间、费用和自然年，下载该区间的全部年度明细。全区间与 2023 年起分别独立建仓，后者的 2023 年结果通常与前者的 2023 年不同。文件内的地址片段可定位选项，例如 `#early/stress/2014`。线上页面在年化研究的「跨市场收益差拆解」，打开时还会核对原研究归档摘要、截止日期、两组收益与期末资产。
