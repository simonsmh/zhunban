"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import {
  errorMessage, ExitParameterFields, primaryButton, secondaryButton, toDraft, toParameters, useExitParameterDraft,
} from "./ExitParameterFields";

export function PositionExitSettings({ onSaved }: { onSaved: () => void }) {
  const { profile, draft, setDraft, loadError } = useExitParameterDraft();
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const parameters = draft ? toParameters(draft) : null;

  async function save() {
    if (!parameters) return;
    setSaving(true);
    setNotice(null);
    setError(null);
    try {
      const saved = await api.saveExitTracking(parameters);
      setDraft(toDraft(saved));
      setNotice("已保存。持仓跟踪与 P1 提醒使用这组参数。");
      onSaved();
    } catch (failure) {
      setError(errorMessage(failure, "保存跟踪参数失败。"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section id="exit-tracking" className="card-surface scroll-mt-[calc(var(--app-header-height,3.5rem)+1rem)] space-y-3 p-4 sm:p-5">
      <h2 className="text-sm font-bold text-slate-900">实盘离场跟踪设置</h2>
      <p className="text-xs text-slate-500">保存后应用于 T+1 持仓跟踪与 P1 提醒。</p>
      {draft && profile ? (
        <>
          <ExitParameterFields draft={draft} onChange={setDraft} disabled={saving} />
          <div className="flex flex-wrap gap-2">
            <button type="button" className={primaryButton} disabled={!parameters || saving} onClick={() => void save()}>
              {saving ? "保存中…" : "保存跟踪参数"}
            </button>
            <button type="button" className={secondaryButton} disabled={saving} onClick={() => setDraft(toDraft(profile.defaults))}>
              填入默认值
            </button>
          </div>
        </>
      ) : loadError ? <p role="alert" className="text-xs text-red-700">{loadError}</p>
        : <p className="text-xs text-slate-500">正在读取跟踪参数…</p>}
      {notice && <p role="status" className="text-xs font-semibold text-emerald-700">{notice}</p>}
      {error && <p role="alert" className="text-xs font-semibold text-red-700">{error}</p>}
    </section>
  );
}
