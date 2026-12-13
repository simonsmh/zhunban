"use client";

import { useState, type ComponentType } from "react";
import { ChevronDown } from "lucide-react";
import type { Control } from "@/components/CrossReport";

export default function CrossSources(control:Control) {
  const [View,show]=useState<ComponentType<{control?:Control}>|null>(null);
  const [error,setError]=useState(false);
  async function load() {
    if(View)return;
    setError(false);
    try {
      const component=await import("./CrossReport");
      show(()=>component.default);
    } catch {setError(true);}
  }
  return <details className="cross-sources" id="cross-sources" onToggle={e=>{if(e.currentTarget.open)void load();}}>
    <summary><span>收益差拆解 · 基金、隔夜与日内</span><ChevronDown/></summary>
    {View?<View key={control.period} control={control}/>:error?
      <button type="button" className="text-btn" onClick={()=>void load()}>归因暂未载入，点此重试</button>:
      <p role="status" className="footnote">正在载入独立归因账本…</p>}
  </details>;
}
