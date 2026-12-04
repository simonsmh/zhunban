import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { ExitTrackingParameters, ExitTrackingProfile } from "@/lib/types";

export const exitFields: Array<{
  key: keyof ExitTrackingParameters;
  label: string;
  min: number;
  max: number;
  step: number;
}> = [
  { key: "weak_open_pct", label: "弱势低开阈值（%）", min: -10, max: 0, step: 0.1 },
  { key: "strong_open_pct", label: "强势高开阈值（%）", min: 0.1, max: 10, step: 0.1 },
  { key: "weak_wait_minutes", label: "弱势观察（分钟）", min: 0, max: 30, step: 1 },
  { key: "flat_wait_minutes", label: "平开观察（分钟）", min: 0, max: 30, step: 1 },
  { key: "flat_target_pct", label: "平开转强所需涨幅（%）", min: 0.1, max: 10, step: 0.1 },
];

export const inputClass = "mt-1 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-sm text-slate-900";
export const secondaryButton = "rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50";
export const primaryButton = "rounded-lg bg-slate-900 px-3 py-2 text-xs font-semibold text-white hover:bg-slate-700 disabled:opacity-50";

export function errorMessage(error: unknown, fallback: string): string {
  const detail = (error as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && typeof detail[0]?.msg === "string") return detail[0].msg;
  if (detail && typeof detail === "object" && "message" in detail && typeof detail.message === "string") {
    return detail.message;
  }
  return fallback;
}

type ParameterDraft = Record<keyof ExitTrackingParameters, string>;

export function toDraft(parameters: ExitTrackingParameters): ParameterDraft {
  return {
    weak_open_pct: String(parameters.weak_open_pct),
    strong_open_pct: String(parameters.strong_open_pct),
    weak_wait_minutes: String(parameters.weak_wait_minutes),
    flat_wait_minutes: String(parameters.flat_wait_minutes),
    flat_target_pct: String(parameters.flat_target_pct),
  };
}

export function toParameters(draft: ParameterDraft): ExitTrackingParameters | null {
  const invalid = exitFields.some(({ key, min, max, step }) => {
    const value = Number(draft[key]);
    return !draft[key].trim() || !Number.isFinite(value) || value < min || value > max || (step === 1 && !Number.isInteger(value));
  });
  if (invalid) return null;
  return {
    weak_open_pct: Number(draft.weak_open_pct),
    strong_open_pct: Number(draft.strong_open_pct),
    weak_wait_minutes: Number(draft.weak_wait_minutes),
    flat_wait_minutes: Number(draft.flat_wait_minutes),
    flat_target_pct: Number(draft.flat_target_pct),
  };
}

export function useExitParameterDraft() {
  const [profile, setProfile] = useState<ExitTrackingProfile | null>(null);
  const [draft, setDraft] = useState<ParameterDraft | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    api.getExitTracking().then((config) => {
      if (!active) return;
      setProfile(config);
      setDraft(toDraft(config.parameters));
    }).catch(() => {
      if (active) setLoadError("无法加载跟踪参数，请刷新后重试。");
    });
    return () => { active = false; };
  }, []);
  return { profile, draft, setDraft, loadError };
}

export function ExitParameterFields({ draft, onChange, disabled }: {
  draft: ParameterDraft;
  onChange: (draft: ParameterDraft) => void;
  disabled: boolean;
}) {
  return (
    <div className="grid grid-cols-2 gap-2.5">
      {exitFields.map(({ key, label, min, max, step }) => (
        <label key={key} className="text-xs font-medium text-slate-700">
          {label}
          <input type="number" min={min} max={max} step={step} value={draft[key]} className={inputClass}
            disabled={disabled} onChange={(event) => onChange({ ...draft, [key]: event.currentTarget.value })} />
        </label>
      ))}
    </div>
  );
}
