import type { Metadata, Viewport } from "next";
import "./globals.css";
import "./workspace.css";
import "./investing.css";
import "./lab.css";
import "./cross-sources.css";
import "./short-work.css";
import "./news-work.css";
import "./fund-work.css";
import "./market-work.css";
import { MarketProvider } from "@/components/MarketProvider";
import { AppShell } from "@/components/AppShell";

export const metadata: Metadata = {
  title: "准板 · 长短期策略工作台",
  description: "跟踪宽基 ETF 成交、对比历史年化与回撤，查看 A 股短线风控、公告和快讯。",
  manifest: "/manifest.webmanifest",
  appleWebApp: { capable: true, statusBarStyle: "default", title: "准板" },
  icons: { icon: "/icons/icon.svg", apple: "/icons/icon.svg" },
};

export const viewport: Viewport = { themeColor: "#f4f6f9", width: "device-width", initialScale: 1 };

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body className="min-h-screen antialiased">
        <MarketProvider><AppShell>{children}</AppShell></MarketProvider>
      </body>
    </html>
  );
}
