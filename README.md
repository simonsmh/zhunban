# 短线台（zhunban）· A股短线打板监控与交易策略系统

面向 A 股主板（10cm）的高纪律性、可量化校验的短线打板监控与交易执行 PWA 系统，采用 **Vercel (Next.js PWA) + Northflank (FastAPI + PostgreSQL 16) + 原生 Web Push API (VAPID)** 零成本常驻架构。

## 核心能力

- **P0 大盘风控总闸门**：实时监控炸板率（> 35%）、跌停家数（≥ 12 家）与昨涨停大面占比（> 25%）；触发防守时全局置顶红色横幅，自动锁定「出手」指令并静默屏蔽 P2 推送。
- **精确涨停价驱动**：后端以 `Decimal(prev_close * 1.10).quantize(0.01, ROUND_HALF_UP)` 预计算精确涨停价，替代易失真的固定 `+9.8%`。
- **盘前-盘中-次日全闭环**：09:25 竞价自动核对剔除 → P3 准备预警 / P2 扫板（模式 A）与确认封板·回封（模式 B）及尾盘/高频烂板/巨量换手反向否决 → 刚性仓位上限与冷静期减半 → 次日三档分时均线离场提醒。
- **零 0 值兜底与 100% 溯源**：东财主源 3 次超时/空列表自动熔断切换腾讯备源，60 秒半开探测恢复；缺数严格渲染 `—（获取失败）`；公告排雷与快讯 100% 标注来源平台、发布时间与原文链接。
- **零成本 Web Push + 多端 Webhook**：支持 VAPID 浏览器离线推送（内置 iOS Safari 主屏幕安装引导）及企业微信、钉钉、飞书、Bark Webhook。

## 本地运行

### 1. 后端（FastAPI）
```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

运行单元测试与 API 集成测试：
```bash
PYTHONPATH=. pytest -v tests/
```

### 2. 前端（Next.js PWA）
```bash
cd frontend
npm install
npm run dev
```

默认前端访问 `http://localhost:3000`，后端访问 `http://localhost:8000`。

也可以在仓库根目录运行 `docker compose up -d --build`，同时启动前端、后端、PostgreSQL 和 Redis。
独立部署后端时，可配置 `REDIS_URL` 共享实盘日 K 和分时缓存。Redis 不可用时，后端继续使用进程内缓存和上游行情。

### 扶摇行情接入

后端从 `HITHINK_FINANCE_API_KEY` 或当前用户的 `hithink-finance/credentials.env` 读取凭据。
部署时在 Northflank 后端服务配置 `HITHINK_FINANCE_API_KEY` Secret。
大盘指数、两市成交额、涨停／炸板／跌停池、连板候选及日线优先使用扶摇。扶摇不可用时保留东方财富、腾讯等备源。涨跌家数、分钟分时和五档盘口继续使用现有行情入口。
涨跌停池按北京时间交易日校验。盘前或缺数时可展示历史快照，实盘风控等待当日数据。
预案池同步优先采用扶摇终态竞价涨跌幅及量比，开盘达到涨停价时结合五档盘口判断一字板。

### 涨停回测行情归档

后端启动后会定时从免费腾讯行情补采沪深主板非 ST 收盘涨停标的的买入日和次日分钟序列。收盘确定后才保存完整交易日，数据写入应用数据库，重启会继续补采源站近期仍可用的日期。后端停机超过源站窗口时，早于窗口的未存行情需要其他历史来源才能补齐。

回测优先使用归档，日期可选到更早的已存样本。「筛选股价和总市值」使用样本当日涨停价及总市值。启用市值筛选时，缺少同日市值的样本会列在排除原因里。寻优在选定样本上搜索离场参数。

回测页的「双区间防守方案」预填涨停价 5–50 元、总市值 20–180 亿元、每笔 100 股和次日 30 分钟观察。首次相对模拟买入价触发 −2% 止损或 +4% 止盈时，按该分钟价格模拟卖出，未触发的按最后一分钟估值。

## 部署清单

- **Northflank (Service 1)**：基于仓库根目录 [`Dockerfile`](./Dockerfile) 构建（单 worker 多协程 Uvicorn），绑定 Postgres 16 Addon，配置 `DATABASE_URL`、`VAPID_PUBLIC_KEY`、`VAPID_PRIVATE_KEY`、`VAPID_SUBJECT`、`CORS_ORIGINS`。
- **Vercel (Hobby)**：Root Directory 指向 `frontend`，配置 `NEXT_PUBLIC_API_BASE_URL`、`NEXT_PUBLIC_WS_URL`、`NEXT_PUBLIC_VAPID_PUBLIC_KEY`。
