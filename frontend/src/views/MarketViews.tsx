"use client";

import { usePathname } from "next/navigation";
import type { ComponentType } from "react";
import { isMarketPath, type MarketPath } from "@/lib/marketPaths";
import { ChevronRight } from "lucide-react";
import Link from "@/components/WorkspaceLink";
import Home from "./Home";
import Etf from "./Etf";
import Research from "./Research";
import Lab from "./Lab";
import Market from "./Market";
import News from "./News";

// The offline viewer renders Lab directly and does not ship this separate Next route.
function OnlineLab() {
  return <Lab experiment={
    <Link href="/lab/balance" className="lab-balance-entry">
      <strong>股债金试验</strong><span>比较标普、纳指与恒生的不同搭配</span><ChevronRight aria-hidden />
    </Link>
  } />;
}

const screens: Record<MarketPath, ComponentType> = {
  "/": Home, "/etf": Etf, "/research": Research, "/lab": OnlineLab, "/market": Market, "/news": News,
};

// Account access is checked by AppShell, and independently by every underlying API.
export default function MarketViews() {
  const path = usePathname();
  if (!isMarketPath(path)) return null;
  const View = screens[path];
  return <View />;
}
