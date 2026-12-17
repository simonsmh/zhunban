# 准板

准板把 A 股短线跟踪、ETF 长期研究和新闻提醒放在同一个工作台。运行时只需要本仓库。Hive 的 ETF 目录、同刻成交额对比、金十快讯和趋势指标已移入准板。系统没有券商下单入口，持仓和成交仅供用户记录。

## 工作台

默认打开就能用，无需注册、登录或输入令牌。公共行情和研究结果共享。自选、预案、持仓、回放参数和提醒保存在服务端，按浏览器 Cookie 区分。同一个浏览器的标签页共享记录，换设备、清除 Cookie 或使用新的无痕窗口后会从空白记录开始。请避免在公共设备上填写敏感信息。

| 入口 | 用途 | 范围 |
| --- | --- | --- |
| [策略总览](http://localhost:3000/) · [市场情绪](http://localhost:3000/market) | 指数、两市成交额、涨跌家数、封板与炸板、行情时效 | 公共行情 |
| [ETF 观察](http://localhost:3000/etf) | 按 84 个类别查 403 只目录基金，比较同指数费率、日线、同刻成交额、公告与净值，设置自选阈值 | 行情共享，自选按浏览器保存 |
| [年化研究](http://localhost:3000/research) | 六个模型、历史净值、持有窗口、分项损益、盘前目标、跨市场与同指数对照、本金和调仓频率、登记后模拟 | 共享研究和登记记录 |
| 年化研究 → [股债金试验](http://localhost:3000/lab/balance) | 同样投入 20 万元，比较七组固定目标的扣费净值与回撤，含纳指、恒生和减金增债 | 固定至 2026-12-14 的独立历史快照，不写入账本或登记策略 |
| [组合回测](http://localhost:3000/lab) | 比较固定仓位、AI 和上月波动控仓，按月追加、切换调仓和费用、逐月重新建仓，查看盘前冻结的独立 AI 对照 | 历史模拟参数仅在本页内存，登记公开只读 |
| [预案与指令](http://localhost:3000/watchlist) | 从收盘名单建立下个交易日预案，核对竞价、盘口时效、风控与仓位上限 | 短线交易 |
| [持仓与归因](http://localhost:3000/portfolio) | 查看手动记录的持仓、交易记录及离场规则 | 短线交易 |
| [涨停回测](http://localhost:3000/backtest) | 复盘真实分钟行情和模拟离场，按日线比较封板与炸板的隔夜价格表现 | 短线交易 |
| [消息中心](http://localhost:3000/news) · [提醒订阅](http://localhost:3000/alerts) | 金十、东方财富和新浪财经快讯、公告原文、采集延迟、个人关键词、采集中断与恢复、免打扰和站内回执 | 公共快讯，个股公告按预案和持仓匹配，基金公告和年化跟踪需单独订阅 |

## 常用操作

- **查行情或找功能**。电脑按 Ctrl + K，Mac 按 ⌘ + K，手机点页头的放大镜。可以搜代码、基金名称、跟踪标的，也可以用“定投”“回撤”“卖出”“提醒”等关键词。
- **查美股宽基 ETF**。[标普 500](http://localhost:3000/etf?group=标普500)（4 只）与[纳斯达克 100](http://localhost:3000/etf?group=纳斯达克100)（3 只）各自分组。搜索“标普500”“纳指”“NASDAQ”或基金代码，可查行情、费率、公告及同日净值价差。观察目录含国泰 513100、广发 159941、华夏 513300。其中 513100 同时用于股债金历史试验，不改变年化研究、原组合回测或已订阅的研究基金公告范围。
- **查港股 ETF**。点「分组」中的「港股 ETF」或打开[全部港股 ETF](http://localhost:3000/etf?group=港股)，查看沪深上市的 206 只港股基金。可搜“恒科”“HSI”“恒生国企”或基金代码，或直接看[恒生科技](http://localhost:3000/etf?group=恒生科技)（14 只）、[恒生指数](http://localhost:3000/etf?group=恒生指数)（5 只）、[恒生中国企业](http://localhost:3000/etf?group=恒生中国企业)（4 只）。点基金详情里的“同标的比较”，只对比同一基准。见[覆盖口径](docs/methods.md#港股-etf-观察目录)。
- **查黄金 ETF**。搜索“黄金”或选[全部黄金 ETF](http://localhost:3000/etf?group=黄金)查看上金所清单中的 14 只。按基准分为[黄金9999](http://localhost:3000/etf?group=黄金9999)和[上海金](http://localhost:3000/etf?group=上海金)，每组 7 只。打开详情比较同标的费率、规模和成交额；不包含黄金股 ETF 或联接基金。
- **查国债 ETF**。搜索“国债”或选[全部国债 ETF](http://localhost:3000/etf?group=国债)查看 7 只。搜“1-3年”“5年”“5-10年”“10年”“30年”或“基准做市”可缩小范围。两只 30 年产品分属中债和上证指数，年化研究仍只用 5 年国债 511010。
- **查一只基金的用途**。在“ETF 观察”输入代码，或选分组再选基金。列表选中行、详情和自选按钮对应同一只基金。带“研究标的”的基金可点“查看年化模型配置”，核对已登记的目标比例。选定的策略会随这只基金单独保留到整页刷新。
- **算自己的投入**。在总览点“试算组合收益”，手机点底栏“回测”。填写初始本金和每月追加，选择起始月。顶部显示投入、期末资产、扣费盈亏和回撤。点“扣费年化”或“最大回撤”可核对当前区间的计算口径和具体日期。“回测参数”里可改结束月、费率和成交限制。
- **看一次下跌经历了什么**。点“最大回撤”，再点“在图上看回撤”。图上标出前高、最低点和收复日期。点“放大这段”可逐日查看。组合回测也会显示扣除追加本金后，从前高到低点账户金额的变化。
- **比较方案**。在“组合回测”点业绩下的差额，查看每只基金和交易成本让两组相差多少钱。点“互换方案”可沿用相同的金额和日期。点“换个起点比较”可检查换月建仓后的结果。更多研究在“年化研究”的目录里，搜“换个时间”或“每只基金”。
- **读相近报道**。首页和消息中心会合并展示两分钟内相邻、不同来源且关键引语或多组数字吻合的普通快讯。两条原文都保留，筛选和搜索时逐条显示。重要、风险和修订类快讯不参与这项折叠。
- **查提醒与预案**。在消息中心筛选关键词后，可以把搜索词带到提醒设置。确认添加并保存才会生效。手机底栏的“更多”还可进入预案、持仓和涨停回测。手工记录不会发出交易指令。

## 本地运行

推荐 Python 3.12、Node.js 22 和两个终端。首次接入已有数据库前，请先读[迁移与回滚](docs/operations.md)。要延续其他机器已登记的模拟跟踪，先导入研究归档，再启动采集。

在仓库根目录准备后端，使用默认 SQLite 或在 `backend/.env` 中设置 PostgreSQL。将同花顺扶摇密钥放在服务端的 `HITHINK_FINANCE_API_KEY`，也可以沿用本机 hithink-finance 的 `credentials.env`。不填写时，部分页面仍能使用备源或已存归档，完整市场广度、盘中 ETF 抽样和隔夜日线采集等能力受限。

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

在第二个终端进入仓库根目录并启动前端。

```bash
cd frontend
npm ci
npm run dev
```

打开 [http://localhost:3000](http://localhost:3000)。Next.js 默认把同源的 `/api` 和 `/ws` 转到本机 8000 端口。自定义后端地址时在 `frontend/.env.local` 设置 `API_PROXY_TARGET`。生产构建需要在 `npm run build` 之前配置，启动用 `npm start`。API 健康检查在 [http://localhost:8000/api/health](http://localhost:8000/api/health)。

## Docker Compose

在仓库根目录执行以下命令。Compose 会启动 PostgreSQL 19、Redis、FastAPI 和 Next.js。应用默认只向宿主机回环地址发布端口。可用 `FRONTEND_PORT`、`BACKEND_PORT` 更改端口。

```bash
docker compose up -d --build
docker compose ps
```

Compose 从当前 shell 或显式指定的环境文件获取同花顺密钥。不要把带有本地 SQLite 地址的 `backend/.env` 直接用作 Compose 的部署配置。首次启动数据库前，设置并持久保存独立的高熵 `POSTGRES_PASSWORD`，宜用十六进制以便构造数据库 URL。内置本地默认口令只供隔离开发。使用反向代理时同时转发 `/api` 和 `/ws`，支持 WebSocket Upgrade，配置实际访问源和 HTTPS。详见[部署与数据保存](docs/operations.md)。

## Vercel 与 Northflank

Vercel 的 Root Directory 设为 `frontend`。Northflank 在仓库根目录使用 `Dockerfile`，运行单个 Uvicorn worker，连接持久 PostgreSQL。后端配置 `DATABASE_URL`、`HITHINK_FINANCE_API_KEY`、`CORS_ORIGINS` 和 HTTPS。部署到原服务时保留已有密钥，公共工作台不需要签发访问令牌。

Redis 为可选的共享行情缓存。只给后端设置 `REDIS_URL`。使用 Upstash 时请选 TLS 连接串 `rediss://default:已编码的密码@主机:端口/0`。Redis 不能代替 PostgreSQL。详见[缓存配置和验证](docs/operations.md#共享行情缓存)。

在 Vercel 设置 `NEXT_PUBLIC_API_BASE_URL` 为后端的 HTTPS 源地址，`NEXT_PUBLIC_WS_URL` 为同一服务的 WSS 地址加 `/ws`。前端从同源 `/api` 读取数据和下载文件，Next.js 代理到后端。显式设置的 `API_PROXY_TARGET` 优先于 `NEXT_PUBLIC_API_BASE_URL`。跨域实时连接使用同源签发、绑定来源、60 秒内有效的一次性连接凭据，浏览器无需开启第三方 Cookie。修改构建变量后要重新部署前端。

首次启动时，快讯、行情、ETF、长期和短线研究分别就绪，可能需要数分钟。可在站点的 `/api/health` 查看后端状态，分别打开 ETF 和年化研究查看数据日期。健康检查通过仅代表服务可访问。见[全平台数据源、实时风控与研究版本](docs/data-sources.md)。

下一轮维护使用[按数据产物统一取数的迁移方案](docs/data-products-migration.md)；午间核对是独立的一次性公开读取，不是新的行情来源、后台开关或风控规则。

## 长期组合与 AI 观察

[组合回测](http://localhost:3000/lab)默认从两种波动预测均可用的 2017 年 4 月开始，用 20 万元一次投入，按月调仓，只使用前收现金。更改本金、每月追加、费用、频率、风险预算或控仓方式，浏览器会用同一批行情重算六套账。“自定配比”允许调整四只 ETF 的比例，本机重训波动模型并把对照扩展到九套，可自由选择参照组。可在“逐月重新建仓”比较不同起点的三年和五年表现，查看不利区间，导出逐日持仓、逐笔成交、预测和完整账本。历史行情与参数均不会触发真实交易。

- [回测说明](docs/lab.md)区分时间加权净值、按投入日期计算的 XIRR、累计投入与期末资产。另见[自定配比复核](docs/lab.md#复算自定配比)、[长期持有](docs/durability.md)、[定期追加](docs/savings.md)与[收益差拆分](docs/contributions.md)。
- [复核账本与续算](docs/lab.md#复核账本与续算)在浏览器内重算之前导出的完整账本 JSON。保留原持仓、现金和应收分红，单独查看此后追加的本金、净盈亏和回撤。
- [成交额压力测试](docs/lab.md#成交额压力测试)比较不限与前日成交额的 0.1%、1%、5%。在“回测参数”或结果表中点选上限，查看首次受限的订单。启用后可导出开盘受限、限量和资金不足三部分未成交份额。
- [AI 控仓](docs/risk-model.md)使用本地滚动岭回归估计下月年化波动。仅在预测超过目标时收缩仓位，保留固定仓位和上月波动对照。无需外部模型或密钥。[独立账本](docs/lab-audit.md)显示预测误差降低不保证收益更高。
- [两地股票分配](http://localhost:3000/lab#region)保持股票合计目标 40%，在均分、AI 与近月分配之间逐月重建账本。[历史对照](docs/region.md)包含未通过替换标准的窗口。
- [AI 观察](http://localhost:3000/lab#paper)按[登记规则](docs/ai-shadow.md)独立锁定盘前模拟目标，只凭登记后可核验的行情记账。网页修改参数不改变这三组固定方案。

## 研究与验证

在[年化研究](http://localhost:3000/research)顶部或研究目录中打开[股债金试验](http://localhost:3000/lab/balance)。这是独立的历史对照，默认跨市场分散对原股债金均衡。可直接打开[纳指 10% 对跨市场](http://localhost:3000/lab/balance?plan=C&vs=B)、[从纳指换出 5% 给恒生](http://localhost:3000/lab/balance?plan=D&vs=C)、[从标普换出 5% 给恒生](http://localhost:3000/lab/balance?plan=F&vs=B)或[减金增债的回撤](http://localhost:3000/lab/balance?plan=G&vs=C&view=dd)。试验保留 2014-08-29 前收至 2026-12-14 的归一化组合净值（小数点后 9 位）和固定参数，不发布个券行情，不接入登记、通知或账本导入。运行 `cd frontend && npm run test:balance` 核对数据摘要、七组结果及对照关系。

1. [年化研究与短线统计口径](docs/methods.md)列出数据源、模型、费用、回撤、筛选条件和真实交易的差异。
2. 在 `backend` 虚拟环境中运行 `python -m app.audit_research` 可直接按数据库中已核验的真实行情对账。开启公共研究时加 `--url http://127.0.0.1:3000` 可直接核对浏览器接到的报告。
3. 用 `python -m app.research_archive export /安全目录/annual.json.gz` 导出长期研究及登记，用 `python -m app.replay_archive export /安全目录/replay.json.gz` 导出短线行情和隔夜观察。两份文件均不含账户记录。导入前需要核对导出端提供的完整摘要。步骤见[研究交接](docs/operations.md#研究交接)。
4. 隔夜观察初次自动获取 5 个交易日，随后按收盘更新，最多保留 60 个信号日。要一次补足历史，在后端停机时运行 `python -m app.collect_overnight`。该命令需要同花顺密钥，首次补全会产生数百次行情请求。
5. 用 `python -m app.audit_prices --output /安全目录/全新子目录` 独立拉取腾讯和新浪不复权价，与研究归档逐日对照、重算全部区间。此步骤需要多次行情请求，来源受限或交易日不同则停止。结果包含两份 CSV 和供离线复核的 `quotes.json.gz`，命令会打印对应摘要。离线复核加 `--prices /原目录/quotes.json.gz --sha256 "$QUOTES_SHA256"`，使用新的输出目录。对照不会改写已登记的行情和策略。
6. [跨市场分散](docs/diversification.md)、[同指数替换](docs/replication.md)、[执行时点和警示](docs/execution.md)、[本金与调仓频率](docs/capital.md)采用冻结区间。配齐三份独立行情文件及同版六只 ETF 数据后，可以按[离线复核](docs/operations.md#离线复核)重建结果。[跨市场登记后观察](docs/paired-observation.md)单独记录调仓日的开盘证据。服务离线错过窗口会影响模拟敞口。
7. 在后端使用 `python -m app.collect_profiles --output /安全目录/新目录` 拉取基金公开资料，检查分组、跟踪标的、管理与托管费、净资产规模日。复核后再人工替换 `app/data/etf_profiles.json`。资料变化不自动修改研究费用或标的。
8. 可按[生成离线工作台](tools/snapshot/README.md)导出单个 HTML，断网查看行情、年化、快讯和可选的涨停回测，下载逐笔明细。
9. 前端静态检查用 `npm run lint` 和 `npm run build`。业务验收应使用真实来源与浏览器。不要往应用数据库写示例持仓、人工竞价或合成行情。

未接通交易所行情时保留最近可核验的结果并提示时效。数据和历史回放不构成收益承诺。模型登记后的表现需等实际交易日收盘，观察不足一年时不外推年化。
