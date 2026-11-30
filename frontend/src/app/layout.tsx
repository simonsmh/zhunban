import type { Metadata, Viewport } from "next";
import "./globals.css";
import { MarketProvider } from "@/components/MarketProvider";
import { AppShell } from "@/components/AppShell";

export const metadata: Metadata = {
  title: "短线台 · A股短线打板监控与交易策略系统",
  description:
    "高纪律性、可量化校验的 A 股主板（10cm）打板辅助监控与交易执行 PWA 系统：P0大盘总闸门、精确涨停价、次日分时离场、20笔滚动EV归因。",
  manifest: "/manifest.webmanifest",
  appleWebApp: {
    capable: true,
    statusBarStyle: "default",
    title: "短线台",
  },
  icons: {
    icon: "/icons/icon.svg",
    apple: "/icons/icon.svg",
  },
};

export const viewport: Viewport = {
  themeColor: "#DC2626",
  width: "device-width",
  initialScale: 1,
  maximumScale: 1,
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN">
      <body className="min-h-screen antialiased">
        <MarketProvider>
          <AppShell>{children}</AppShell>
        </MarketProvider>
      </body>
    </html>
  );
}
