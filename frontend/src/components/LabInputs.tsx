"use client";

import { useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { ChevronDown } from "lucide-react";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import type { Scenario } from "@/lib/lab";
import { number } from "@/lib/investing";

type AmountKey = "capital" | "monthlyContribution";
const limits = {
  capital: { caption: "初始本金", min: 10000, max: 1000000, hint: "本金须为 1 万至 100 万元的整数" },
  monthlyContribution: { caption: "每月追加", min: 0, max: 100000, hint: "月投须为 0 至 10 万元的整数" },
};

function AmountField({ field, value, set, reverted, notifyReset }: {
  field: AmountKey; value: number; set: (n: number) => void;
  reverted: boolean; notifyReset: (key: AmountKey | null) => void;
}) {
  const id = useId();
  const [draft, edit] = useState<string | null>(null);
  const firstClick = useRef(false);
  const { caption, min, max, hint } = limits[field];
  const amount = Number(draft);
  const valid = draft !== null && /^\d+$/.test(draft) && amount >= min && amount <= max;
  const pending = valid && amount !== value;
  const error = draft !== null && !valid;
  // Keep typing local to this field. Replaying the entire history per keystroke
  // would interrupt the next keystroke, especially with several custom books.
  const commit = useEffectEvent(() => { if (pending) set(amount); });
  useEffect(() => {
    if (!pending) return;
    const timer = window.setTimeout(commit, 400);
    return () => window.clearTimeout(timer);
  }, [pending, amount]);
  return <Field data-invalid={error || undefined}>
    <FieldLabel htmlFor={id}>{caption}（元）</FieldLabel>
    <Input id={id} type="text" inputMode="numeric" autoComplete="off" enterKeyHint="done"
      data-amount={field} value={draft ?? number(value, 0)} aria-invalid={error}
      aria-describedby={error || reverted ? id + "-hint" : undefined}
      onPointerDown={e => { firstClick.current = document.activeElement !== e.currentTarget; }}
      onFocus={e => { notifyReset(null); e.currentTarget.select(); }}
      onClick={e => {
        if (firstClick.current) e.currentTarget.select();
        firstClick.current = false;
      }}
      onChange={e => {
        const text = e.currentTarget.value.normalize("NFKC").trim();
        const grouped = /^\d{1,3}(?:,\d{3})+$/.test(text);
        edit(grouped ? text.replaceAll(",", "") : text);
      }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing) return;
        if (e.key === "Enter") e.currentTarget.blur();
        if (e.key === "Escape") edit(null);
      }}
      onBlur={() => {
        if (pending) set(amount);
        if (error) notifyReset(field);
        edit(null);
      }}/>
    {(error || reverted) && <span id={id + "-hint"} role="status" className="lab-input-help">
      {hint}{reverted && "，已恢复为 " + number(value, 0) + " 元"}
    </span>}
  </Field>;
}

type Inputs = {
  p: Scenario; months: string[]; first: string;
  apply: (next: Scenario) => void; customize: () => void;
};

export default function LabInputs({ p, months, first, apply, customize }: Inputs) {
  const id = useId();
  const [reverted, notifyReset] = useState<AmountKey | null>(null);
  useEffect(() => {
    if (!reverted) return;
    const timer = window.setTimeout(() => notifyReset(null), 4500);
    return () => window.clearTimeout(timer);
  }, [reverted]);
  const latest = months[months.length - 1];
  const presets = new Map<string,string>([[months[0], "全部历史"], [first, "AI 可用以来"]]);
  for (const n of [60, 36, 12]) {
    const start = months.at(-n);
    if (start && !presets.has(start)) presets.set(start, "近 " + n + " 个月");
  }
  for (const date of ["2023-01", latest.slice(0, 4) + "-01"]) {
    if (months.includes(date) && !presets.has(date)) presets.set(date, date.slice(0, 4) + " 年起");
  }
  const custom = p.end !== latest || !presets.has(p.start);
  return <FieldGroup className="lab-money">
    <AmountField field="capital" value={p.capital} set={capital => apply({ ...p, capital })}
      reverted={reverted === "capital"} notifyReset={notifyReset}/>
    <AmountField field="monthlyContribution" value={p.monthlyContribution} set={monthlyContribution => apply({ ...p, monthlyContribution })}
      reverted={reverted === "monthlyContribution"} notifyReset={notifyReset}/>
    <Field>
      <FieldLabel htmlFor={id}>起始月</FieldLabel>
      <div className="lab-period">
        <span aria-hidden>{p.start}<ChevronDown/></span>
        <select id={id} aria-label="快捷回测区间" title={p.start + " 至 " + p.end}
          value={custom ? "selected" : p.start} onChange={e => {
            if (e.target.value === "custom") customize();
            else apply({ ...p, start: e.target.value, end: latest });
          }}>
          {custom && <option value="selected" disabled>{p.start} 至 {p.end}</option>}
          {[...presets].map(([start, name]) => <option key={start} value={start}>{name} · {start} 至 {latest}</option>)}
          <option value="custom">自选起止月份…</option>
        </select>
      </div>
    </Field>
  </FieldGroup>;
}
