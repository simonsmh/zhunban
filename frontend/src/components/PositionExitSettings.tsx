"use client";

import { useEffect, useState } from "react";
import { ChevronDown } from "lucide-react";
import { api } from "@/lib/api";
import type { ExitTrackingParameters } from "@/lib/types";
import {
  errorMessage, exitFields, ExitParameterFields, primaryButton, secondaryButton, toDraft, toParameters, useExitParameterDraft,
} from "./ExitParameterFields";

export function openExitSettings() {
  const panel = document.getElementById("exit-tracking");
  if (!(panel instanceof HTMLDetailsElement)) return;
  panel.open = true;
  panel.querySelector("summary")?.focus({ preventScroll: true });
  panel.scrollIntoView({ block: "start" });
}

export function PositionExitSettings({ onSaved }: { onSaved: () => void }) {
  const { profile, draft, setDraft, loadError, retry } = useExitParameterDraft();
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastSaved, setLastSaved] = useState<ExitTrackingParameters | null>(null);
  const savedParameters = lastSaved ?? profile?.parameters;
  const parameters = draft ? toParameters(draft) : null;
  const changed = savedParameters && exitFields.some(({ key }) => parameters?.[key] !== savedParameters[key]);

  useEffect(() => {
    const reveal = () => { if (location.hash === "#exit-tracking") openExitSettings(); };
    reveal();
    window.addEventListener("hashchange", reveal);
    return () => window.removeEventListener("hashchange", reveal);
  }, []);

  function update(next: NonNullable<typeof draft>) {
    setDraft(next);
    setNotice(null);
    setError(null);
  }

  async function save() {
    if (!parameters) return;
    setSaving(true);
    setNotice(null);
    setError(null);
    try {
      const saved = await api.saveExitTracking(parameters);
      setLastSaved(saved);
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
    <details id="exit-tracking" className="panel short-disclosure">
      <summary>
        <h2>离场跟踪设置</h2>
        <span className="footnote">{saving ? "保存中…" : loadError ? "加载失败" : error ? "保存失败" :
          changed ? "有未保存的修改" : "适用于次日持仓跟踪与 P1 提醒"}</span>
        <ChevronDown aria-hidden />
      </summary>
      <div className="exit-editor">
        {draft && profile ? (
          <>
            <p className="footnote">弱势低开或昨日炸板时，观察一段时间后再判断是否跌破均价线。强势高开时看均价线，平开时看昨收和转强涨幅。保存后生效。</p>
            <ExitParameterFields draft={draft} onChange={update} disabled={saving} />
            <div className="short-actions">
              <button type="button" className={primaryButton} disabled={!parameters || saving} onClick={() => void save()}>
                {saving ? "保存中…" : "保存跟踪参数"}
              </button>
              <button type="button" className={secondaryButton} disabled={saving} onClick={() => update(toDraft(profile.defaults))}>
                填入默认值
              </button>
              {changed && savedParameters && <button type="button" className="text-btn" disabled={saving}
                onClick={() => update(toDraft(savedParameters))}>撤销修改</button>}
            </div>
          </>
        ) : loadError ? <p role="alert" className="short-error">{loadError}<button type="button" className="text-btn" onClick={retry}>重新获取</button></p>
          : <p className="footnote">正在读取跟踪参数…</p>}
        {notice && <p role="status" className="footnote">{notice}</p>}
        {error && <p role="alert" className="short-error">{error}</p>}
      </div>
    </details>
  );
}
