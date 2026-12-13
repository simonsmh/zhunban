# 准板前端

Next.js App Router、TypeScript 和 React。后端、权限和行情配置参见[仓库说明](../README.md)。

```bash
npm ci
npm run dev
```

在 [http://localhost:3000](http://localhost:3000) 查看工作台。默认把 `/api` 和 `/ws` 代理到 `http://127.0.0.1:8000`。自定义时参考 [.env.example](.env.example)，把 `API_PROXY_TARGET` 写进 `.env.local`。线上构建前需确定代理目标。行情和推送私钥只保存在后端。公共工作台无需登录，浏览器自动保存 HttpOnly Cookie。

```bash
npm run lint
npm run build
npm start
```

- `src/components/MarketProvider.tsx` 维护浏览器会话、实时连接和带版本号的行情更新。工作台身份变化时会刷新页面以清除旧数据。
- `src/lib/resource.ts` 按 URL 合并并发请求。切换页面保留筛选与视图，失联时显示已有数据的状态。
- `src/components/Investing.tsx` 复用图表和控件。图表支持方向键、Home、End 和 Escape。
- 交互组件采用 shadcn/ui 的 Base UI 版本和 Tailwind CSS 4。组件源码和许可在 `src/components/ui`，生成配置在 `components.json`。搜索框、分段选择、说明弹层和小屏导航共用键盘、触摸和焦点管理。通用字号、颜色和控件高度在 `src/app/globals.css`，页面布局的样式由 `src/app/layout.tsx` 按顺序引入。
- `WorkspaceFinder` 在本地匹配功能和已加载的 ETF 目录。只有选中目标才会跳转。研究目录可按问题搜索，回测主栏修改金额时复用完整参数面板的模拟引擎。网页和离线快照共用这套组件。
- 策略、数据有效性与写入权限由服务端核验。浏览器仅控制界面状态，不持有交易密钥。
- `public/sw.js` 负责用户明确订阅的浏览器通知。站内提醒不要求浏览器推送权限。

在真实环境检查手机与桌面布局、列表筛选、切换顺序、弱网保留、掉线恢复、两个账户的订阅与退出行为以及 CSV 下载。详细验收步骤见[部署与权限](../docs/operations.md)。
