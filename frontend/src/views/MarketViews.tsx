"use client";

import { usePathname, useRouter } from "next/navigation";
import type { ComponentType } from "react";
import { isMarketPath, type MarketPath } from "@/lib/marketPaths";
import { ChevronRight, Scale } from "lucide-react";
import { balancePath, balanceThrough, balanceTopics, plans } from "@/lib/balanceStudy";
import Link from "@/components/WorkspaceLink";
import Home from "./Home";
import Etf from "./Etf";
import Research from "./Research";
import Lab from "./Lab";
import Market from "./Market";
import News from "./News";

// Only the online workspace ships the standalone study. Keep both its entry
// and its directory action out of the offline viewer, which renders Research directly.
function OnlineResearch() {
  const router = useRouter();
  return <Research balance={{
    open: () => router.push(balancePath),
    entry: <nav className="balance-entry" aria-label="股债金试验">
      <Link href={balancePath} className="balance-open">
        <Scale aria-hidden />
        <strong>股债金试验</strong>
        <span>{plans.length} 组固定配比 · <time>{balanceThrough}</time> 快照</span>
        <ChevronRight aria-hidden />
      </Link>
      <div className="balance-topics">
        {balanceTopics.map(topic => <Link key={topic.href} href={topic.href}
          aria-label={topic.description} title={topic.description}>{topic.name}</Link>)}
      </div>
    </nav>,
  }} />;
}

const screens: Record<MarketPath, ComponentType> = {
  "/": Home, "/etf": Etf, "/research": OnlineResearch, "/lab": Lab, "/market": Market, "/news": News,
};

// Account access is checked by AppShell, and independently by every underlying API.
export default function MarketViews() {
  const path = usePathname();
  if (!isMarketPath(path)) return null;
  const View = screens[path];
  return <View />;
}
