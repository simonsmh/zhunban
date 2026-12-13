import { useEffect, useId, useState } from "react";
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

export const inputClass = "short-input";
export const secondaryButton = "button";
export const primaryButton = "button primary";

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

function invalidParameter(raw: string, { min, max, step }: typeof exitFields[number]) {
  const value = Number(raw);
  return !raw.trim() || !Number.isFinite(value) || value < min || value > max || (step === 1 && !Number.isInteger(value));
}

export function toParameters(draft: ParameterDraft): ExitTrackingParameters | null {
  if (exitFields.some(field => invalidParameter(draft[field.key], field))) return null;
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
  const [attempt, setAttempt] = useState(0);

  function retry() {
    setLoadError(null);
    setAttempt(value => value + 1);
  }

  useEffect(() => {
    let active = true;
    api.getExitTracking().then((config) => {
      if (!active) return;
      setProfile(config);
      setDraft(toDraft(config.parameters));
    }).catch(() => {
      if (active) setLoadError("无法加载跟踪参数。");
    });
    return () => { active = false; };
  }, [attempt]);
  return { profile, draft, setDraft, loadError, retry };
}

export function ExitParameterFields({ draft, onChange, disabled }: {
  draft: ParameterDraft;
  onChange: (draft: ParameterDraft) => void;
  disabled: boolean;
}) {
  const id = useId();
  return (
    <div className="short-fields exit-fields">
      {exitFields.map(field => {
        const { key, label, min, max, step } = field;
        const invalid = invalidParameter(draft[key], field);
        return <label key={key}>
          {label}
          <input type="number" min={min} max={max} step={step} value={draft[key]} className={inputClass}
            aria-label={label} aria-describedby={invalid ? id + key : undefined}
            inputMode={min < 0 ? undefined : step === 1 ? "numeric" : "decimal"}
            aria-invalid={invalid} disabled={disabled} onChange={(event) => onChange({ ...draft, [key]: event.currentTarget.value })} />
          {invalid && <span id={id + key} className="short-error">请输入 {min} 至 {max} 的{step === 1 ? "整数" : "数值"}</span>}
        </label>;
      })}
    </div>
  );
}
