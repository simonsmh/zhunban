"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowUp } from "lucide-react";

const sections = [
  ["lab-trend", "收益走势", "走势"],
  ["lab-compare", "方案对比", "对比"],
  ["lab-holding", "持有风险", "风险"],
  ["paper", "AI 观察", "AI 观察"],
  ["lab-orders", "调仓明细", "明细"],
] as const;

export function locateSection(id: string, retry = 0) {
  const target = document.getElementById(id);
  if (!target) return;
  // A change in dates can replace this section after the totals have painted.
  if (target.closest("[inert]")) {
    if (retry < 30) requestAnimationFrame(() => locateSection(id, retry + 1));
    return;
  }
  if (id === "lab-start") window.scrollTo({ top: 0 });
  else target.scrollIntoView({ block: "start" });
  const focus = target instanceof HTMLDetailsElement ? target.querySelector("summary") : target;
  focus?.focus({ preventScroll: true });
}

export default function LabSections() {
  const nav = useRef<HTMLElement>(null);
  const [active, mark] = useState<string>(sections[0][0]);
  useEffect(() => {
    const track = () => {
      const edge = (nav.current?.offsetHeight ?? 0) + 24;
      // Changing the interval remounts the rolling-period panel.
      const current = sections.findLast(([id]) => {
        const node = document.getElementById(id);
        return node && node.getClientRects().length && node.getBoundingClientRect().top <= edge;
      });
      mark(current?.[0] ?? sections[0][0]);
    };
    let frame = 0;
    const queue = () => {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; track(); });
    };
    const observer = new ResizeObserver(queue);
    if (nav.current?.parentElement) observer.observe(nav.current.parentElement);
    window.addEventListener("scroll", queue, { passive: true });
    window.addEventListener("resize", queue);
    track();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      window.removeEventListener("scroll", queue);
      window.removeEventListener("resize", queue);
    };
  }, []);
  return <nav ref={nav} className="lab-sections" aria-label="回测结果导航">
    {sections.map(([id, label, compact]) =>
      <button key={id} type="button" aria-controls={id} aria-label={label}
        aria-current={id === active ? "location" : undefined} onClick={() => locateSection(id)}>
        <span>{label}</span><span>{compact}</span>
      </button>
    )}
    <button type="button" aria-label="返回回测设置" title="返回回测设置" onClick={() => locateSection("lab-start")}>
      <ArrowUp/><span>改参数</span>
    </button>
  </nav>;
}
