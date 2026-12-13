"use client";

import { usePathname } from "next/navigation";
import type { ComponentType } from "react";
import { isMarketPath, type MarketPath } from "@/lib/marketPaths";
import Home from "./Home";
import Etf from "./Etf";
import Research from "./Research";
import Lab from "./Lab";
import Market from "./Market";
import News from "./News";

const screens: Record<MarketPath, ComponentType> = {
  "/": Home, "/etf": Etf, "/research": Research, "/lab": Lab, "/market": Market, "/news": News,
};

// Account access is checked by AppShell, and independently by every underlying API.
export default function MarketViews() {
  const path = usePathname();
  if (!isMarketPath(path)) return null;
  const View = screens[path];
  return <View />;
}
