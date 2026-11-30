"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Bell,
  BellRing,
  CheckCircle2,
  Plus,
  Send,
  Share,
  Smartphone,
  Trash2,
  Webhook,
} from "lucide-react";
import { api } from "@/lib/api";
import { detectIosNonStandalone, subscribeBrowserWebPush } from "@/lib/push";
import { fmtTimeShort } from "@/lib/format";
import type { AlertHistoryItem, PushSubItem } from "@/lib/types";

const LEVEL_LABELS: Array<{ key: string; label: string }> = [
  { key: "P0", label: "P0 熔断级" },
  { key: "P1", label: "P1 离场/风控" },
  { key: "P2", label: "P2 出手确认" },
  { key: "P3", label: "P3 准备预警" },
  { key: "NEWS", label: "公告排雷" },
];

export default function AlertsPage() {
  const [subs, setSubs] = useState<PushSubItem[]>([]);
  const [history, setHistory] = useState<AlertHistoryItem[]>([]);
  const [isIosBrowser, setIsIosBrowser] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [webhookForm, setWebhookForm] = useState({
    channel_type: "WECOM",
    device_label: "企业微信打板群",
    endpoint: "",
  });

  const loadAll = useCallback(async () => {
    const [sRes, hRes] = await Promise.all([api.getPushSubscriptions(), api.getAlertHistory()]);
    setSubs(sRes.items);
    setHistory(hRes.items);
  }, []);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const ios = detectIosNonStandalone();
      const [sRes, hRes] = await Promise.all([api.getPushSubscriptions(), api.getAlertHistory()]);
      if (!cancelled) {
        setIsIosBrowser(ios);
        setSubs(sRes.items);
        setHistory(hRes.items);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const handleEnableWebPush = async () => {
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await subscribeBrowserWebPush("当前浏览器 Web Push (VAPID)");
      setStatusMsg("Web Push（VAPID）订阅成功！离线状态亦可接收 P0–P3 实时推送。");
      await loadAll();
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "订阅失败");
    } finally {
      setBusy(false);
    }
  };

  const handleAddWebhook = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!webhookForm.endpoint.trim()) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      await api.createPushSubscription({
        channel_type: webhookForm.channel_type,
        endpoint: webhookForm.endpoint.trim(),
        device_label: webhookForm.device_label.trim() || webhookForm.channel_type,
      });
      setWebhookForm({ ...webhookForm, endpoint: "" });
      setStatusMsg("Webhook 订阅通道已保存！");
      await loadAll();
    } catch {
      setErrorMsg("保存 Webhook 失败，请检查 URL 是否有效");
    } finally {
      setBusy(false);
    }
  };

  const handleToggleLevel = async (sub: PushSubItem, levelKey: string) => {
    const nextLevels = { ...sub.sub_levels, [levelKey]: !sub.sub_levels[levelKey] };
    await api.updatePushSubscription(sub.id, { sub_levels: nextLevels });
    await loadAll();
  };

  const handleDeleteSub = async (id: number) => {
    await api.deletePushSubscription(id);
    await loadAll();
  };

  const handleSendTest = async () => {
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await api.sendTestPush();
      setStatusMsg(
        `测试通知已下发（状态：${res.status}）· 触达通道：${res.channels.join("、")}`
      );
      await loadAll();
    } catch {
      setErrorMsg("发送测试通知失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-extrabold tracking-tight text-slate-900">终端订阅与实时推送体系</h1>
          <p className="text-xs text-slate-500 mt-1">
            零成本原生 Web Push API（VAPID）+ 企微 / 钉钉 / 飞书 / Bark 多端 Webhook · P0 否决生效自动静默屏蔽 P2
          </p>
        </div>
        <button
          id="btn-send-test-push"
          type="button"
          disabled={busy}
          onClick={handleSendTest}
          className="btn-tactile inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-red-600 text-white text-xs font-bold hover:bg-red-700 cursor-pointer disabled:opacity-50 shadow-xs"
        >
          <Send className="w-3.5 h-3.5" /> 一键发送测试通知
        </button>
      </div>

      {isIosBrowser && (
        <div className="rounded-2xl bg-amber-50 border border-amber-200 p-4 text-xs text-amber-900 space-y-1.5">
          <div className="flex items-center gap-2 font-bold text-sm">
            <Smartphone className="w-4 h-4 text-amber-700" />
            iOS Safari 离线推送前置步骤：请先添加到主屏幕
          </div>
          <p className="leading-relaxed">
            iOS 16.4+ 要求 PWA 从主屏幕独立启动后方可使用 Web Push。请点击 Safari 底部分享图标{" "}
            <Share className="inline w-3.5 h-3.5 mx-0.5" /> → 选择「添加到主屏幕」→
            从桌面「短线台」图标重新打开，再点击下方「开启本机 Web Push」。
          </p>
        </div>
      )}

      {statusMsg && (
        <div className="flex items-center gap-2 rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2.5 text-xs font-semibold text-emerald-800 animate-enter">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{statusMsg}</span>
        </div>
      )}
      {errorMsg && (
        <div className="rounded-xl bg-red-50 border border-red-200 px-4 py-2.5 text-xs font-semibold text-red-700 animate-enter">
          {errorMsg}
        </div>
      )}

      <section className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="card-surface p-5 flex flex-col justify-between space-y-4">
          <div className="space-y-2">
            <div className="flex items-center gap-2 text-sm font-bold text-slate-900">
              <BellRing className="w-4 h-4 text-red-600" /> 浏览器原生 Web Push（VAPID 零成本直推）
            </div>
            <p className="text-xs text-slate-600 leading-relaxed">
              由 Northflank 后端使用 VAPID 私钥加密直推至 Apple / Google / Mozilla
              推送网关，无需安装原生 App。支持锁屏弹窗、P0/P2 强提醒常驻及点击通知直达标的或公告原文。
            </p>
          </div>
          <button
            id="btn-subscribe-webpush"
            type="button"
            disabled={busy}
            onClick={handleEnableWebPush}
            className="btn-tactile w-full py-2.5 rounded-xl bg-slate-900 text-white text-xs font-bold hover:bg-slate-800 cursor-pointer disabled:opacity-50"
          >
            开启 / 同步本机 Web Push 离线推送
          </button>
        </div>

        <form onSubmit={handleAddWebhook} className="card-surface p-5 space-y-3">
          <div className="flex items-center gap-2 text-sm font-bold text-slate-900">
            <Webhook className="w-4 h-4 text-red-600" /> 开放 Webhook 订阅（企微 / 钉钉 / 飞书 / Bark）
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            <select
              value={webhookForm.channel_type}
              onChange={(e) => setWebhookForm({ ...webhookForm, channel_type: e.target.value })}
              className="rounded-xl border border-slate-300 px-3 py-1.5 text-xs bg-white font-medium"
            >
              <option value="WECOM">企业微信机器人</option>
              <option value="DINGTALK">钉钉机器人</option>
              <option value="FEISHU">飞书机器人</option>
              <option value="BARK">Bark（iOS 强提醒）</option>
              <option value="CUSTOM_WEBHOOK">自定义 Webhook</option>
            </select>
            <input
              placeholder="通道备注名"
              value={webhookForm.device_label}
              onChange={(e) => setWebhookForm({ ...webhookForm, device_label: e.target.value })}
              className="rounded-xl border border-slate-300 px-3 py-1.5 text-xs"
            />
          </div>
          <div className="flex flex-col sm:flex-row gap-2">
            <input
              required
              type="url"
              placeholder="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..."
              value={webhookForm.endpoint}
              onChange={(e) => setWebhookForm({ ...webhookForm, endpoint: e.target.value })}
              className="flex-1 rounded-xl border border-slate-300 px-3 py-2 text-xs font-num"
            />
            <button
              type="submit"
              disabled={busy}
              className="btn-tactile inline-flex items-center justify-center gap-1 px-4 py-2 rounded-xl bg-red-600 text-white text-xs font-bold hover:bg-red-700 cursor-pointer shrink-0"
            >
              <Plus className="w-3.5 h-3.5" /> 绑定
            </button>
          </div>
        </form>
      </section>

      <section className="card-surface p-4 sm:p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-bold text-slate-900">已绑定终端与分级订阅开关</h2>
          <span className="text-[11px] text-slate-400">
            默认仅交易时段 09:15–15:05 活跃（P0 熔断不受免打扰限制）
          </span>
        </div>

        {subs.length === 0 ? (
          <div className="py-6 text-center text-xs text-slate-400">
            暂未绑定离线推送终端（前台 WebSocket 实时通道已自动生效）
          </div>
        ) : (
          <div className="space-y-2.5">
            {subs.map((sub) => (
              <div
                key={sub.id}
                className="metric-well p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="px-2 py-0.5 rounded-md bg-slate-900 text-white text-[10px] font-bold">
                      {sub.channel_type}
                    </span>
                    <span className="text-xs font-bold text-slate-900">{sub.device_label}</span>
                  </div>
                  <div className="mt-1 font-num text-[11px] text-slate-400 break-all sm:truncate sm:max-w-md">
                    {sub.endpoint}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  {LEVEL_LABELS.map((lv) => {
                    const active = sub.sub_levels[lv.key] !== false;
                    return (
                      <button
                        key={lv.key}
                        type="button"
                        onClick={() => handleToggleLevel(sub, lv.key)}
                        className={`btn-tactile px-2.5 py-1 rounded-lg text-[11px] font-semibold border cursor-pointer ${
                          active
                            ? "bg-red-50 text-red-700 border-red-200/80"
                            : "bg-white text-slate-400 border-slate-200"
                        }`}
                      >
                        {lv.label}
                      </button>
                    );
                  })}
                  <button
                    type="button"
                    onClick={() => handleDeleteSub(sub.id)}
                    className="p-1.5 text-slate-400 hover:text-red-600 cursor-pointer"
                    title="移除该通道"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="card-surface overflow-hidden">
        <div className="px-5 py-3.5 border-b border-slate-100 flex items-center justify-between">
          <h2 className="text-sm font-bold text-slate-900 flex items-center gap-1.5">
            <Bell className="w-4 h-4 text-red-600" /> 告警推送回执与历史审计
          </h2>
          <span className="text-[11px] text-slate-400">指数退避重试 3 次 · 410 失效订阅自动清理</span>
        </div>

        {history.length === 0 ? (
          <div className="py-8 text-center text-xs text-slate-400">
            暂无告警推送记录，可点击右上角「一键发送测试通知」或切换上方「高潮分歧（P0熔断）」场景触发实测
          </div>
        ) : (
          <div className="divide-y divide-slate-100">
            {history.map((h) => (
              <div key={h.id} className="p-4 sm:px-5 space-y-1.5 hover:bg-slate-50/50 transition-colors">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span
                      className={`px-2 py-0.5 rounded-md text-[10px] font-bold ${
                        h.level === "P0"
                          ? "bg-red-600 text-white"
                          : h.level === "P1"
                            ? "bg-amber-600 text-white"
                            : "bg-slate-900 text-white"
                      }`}
                    >
                      {h.level}
                    </span>
                    <span className="text-xs font-bold text-slate-900">{h.title}</span>
                  </div>
                  <div className="flex items-center gap-2 text-[11px]">
                    <span
                      className={`px-2 py-0.5 rounded-full font-semibold ${
                        h.delivery_status === "DELIVERED"
                          ? "bg-emerald-50 text-emerald-700"
                          : "bg-red-50 text-red-700"
                      }`}
                    >
                      {h.delivery_status === "DELIVERED" ? "已送达" : h.delivery_status}
                    </span>
                    <span className="font-num text-slate-400">{fmtTimeShort(h.created_at)}</span>
                  </div>
                </div>
                <p className="text-xs text-slate-600 leading-relaxed">{h.body}</p>
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                  <span>{h.source_footer}</span>
                  <span>通道：{h.channel_summary}</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
