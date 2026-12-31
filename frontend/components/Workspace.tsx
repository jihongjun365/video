"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { apiFetch } from "@/lib/api";
import type { AppliedPreset, BootstrapData, TaskView } from "@/lib/types";
import ThemeSwitcher from "./ThemeSwitcher";
import SourcePicker from "./SourcePicker";
import TaskCenter from "./TaskCenter";
import TopUpSheet from "./TopUpSheet";
import FactoryPanel from "./FactoryPanel";
import TalkingHeadPanel from "./TalkingHeadPanel";

function ComplianceBar({ system }: { system: BootstrapData["system"] }) {
  return (
    <footer className="compliance-bar">
      <p>所有导出视频均含「{system.ai_disclosure_text}」显式标识与文件元数据隐式标识。</p>
      <p>「人像口播」为静态人像贴图，非口型同步数字人。</p>
      {!system.moderation_professional && <p className="warn-text">{system.moderation_warning}</p>}
      {system.tts_provider === "edge_tts" && <p className="muted-xs">当前使用 edge-tts 免费配音，依赖境外网络；失败会明确提示静音占位。</p>}
    </footer>
  );
}

export default function Workspace({
  token,
  initialEmail,
  initialCredits,
  onLogout,
}: {
  token: string;
  initialEmail: string;
  initialCredits: number;
  onLogout: () => void;
}) {
  const [data, setData] = useState<BootstrapData | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [email, setEmail] = useState(initialEmail);
  const [credits, setCredits] = useState(initialCredits);
  // 动态定价：提交前试算这条大概扣多少积分（后端 /api/pricing/quote，只回积分不回单价）
  const [quote, setQuote] = useState<{ credits: number; estimated: boolean; note: string } | null>(null);
  const [view, setView] = useState<"create" | "talking_head" | "factory" | "tasks">("create");
  const [topUpOpen, setTopUpOpen] = useState(false);

  // 创作表单默认值由模板/系统注册表提供，用户无需逐项配置
  const [text, setText] = useState("");
  const [styleId, setStyleId] = useState("card_host");
  const [modeId, setModeId] = useState<string | undefined>(undefined);
  const [templateId, setTemplateId] = useState<string | undefined>(undefined);
  const [voice, setVoice] = useState<string | undefined>(undefined);
  const [speechRate, setSpeechRate] = useState(1.0);
  const [mediaIds, setMediaIds] = useState<string[]>([]);
  const [portraitId, setPortraitId] = useState<string | undefined>(undefined);
  const [presetLabel, setPresetLabel] = useState<string | null>(null);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [batchMode, setBatchMode] = useState(false);
  const [uploading, setUploading] = useState(false);

  const [tasks, setTasks] = useState<TaskView[]>([]);
  const [activeIds, setActiveIds] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const authHeaders = useMemo(() => ({ Authorization: `Bearer ${token}` }), [token]);

  const refreshHistory = useCallback(async () => {
    try {
      const res = await apiFetch<{ history: TaskView[] }>("/api/history?limit=200", { headers: authHeaders });
      setTasks((prev) => {
        const active = prev.filter((t) => t.status === "pending" || t.status === "running");
        const map = new Map<string, TaskView>();
        for (const t of [...res.history, ...active]) map.set(t.task_id, t);
        return Array.from(map.values()).sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
      });
    } catch {
      // 历史刷新失败不打断当前创作
    }
  }, [authHeaders]);

  useEffect(() => {
    apiFetch<BootstrapData>("/api/bootstrap", { headers: authHeaders })
      .then((boot) => {
        setData(boot);
        if (boot.user) {
          setEmail(boot.user.email);
          setCredits(boot.user.credits);
        }
        setLoadError(null);
      })
      .catch((e: any) => setLoadError(`加载工作台配置失败：${e.message}`));
    refreshHistory();
  }, [authHeaders, refreshHistory]);

  // 动态定价试算：文案改了 500ms 后再问后端要预估积分（防抖，避免每个键都打一次接口）
  useEffect(() => {
    const payload = batchMode
      ? text.split("\n").map((l) => l.trim()).filter(Boolean).slice(0, 10)
      : text.trim() ? [text.trim()] : [];
    if (!payload.length) {
      setQuote(null);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        let total = 0;
        let estimated = false;
        let note = "";
        for (const t of payload) {
          const q = await apiFetch<{ credits: number; credits_estimated: boolean; note: string }>(
            "/api/pricing/quote",
            {
              method: "POST",
              headers: { "Content-Type": "application/json", ...authHeaders },
              body: JSON.stringify({ kind: "text", text: t }),
            }
          );
          total += q.credits;
          estimated = estimated || q.credits_estimated;
          note = q.note;
        }
        if (!cancelled) setQuote({ credits: total, estimated, note });
      } catch {
        if (!cancelled) setQuote(null); // 试算失败不影响正常提交，只是不显示预估
      }
    }, 500);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [text, batchMode, authHeaders]);

  // 轮询进行中的任务，完成后自动刷新历史
  useEffect(() => {
    if (!activeIds.length) return;
    let cancelled = false;
    const timer = setInterval(async () => {
      const results = await Promise.all(
        activeIds.map((id) => apiFetch<TaskView>(`/api/tasks/${id}`, { headers: authHeaders }).catch(() => null))
      );
      if (cancelled) return;
      const finished = results.filter((r): r is TaskView => !!r && (r.status === "done" || r.status === "failed"));
      setTasks((prev) => {
        const map = new Map(prev.map((t) => [t.task_id, t]));
        for (const r of results) {
          if (r) map.set(r.task_id, { ...map.get(r.task_id), ...r });
        }
        return Array.from(map.values()).sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
      });
      if (finished.length) {
        setActiveIds((ids) => ids.filter((id) => !finished.some((f) => f.task_id === id)));
        refreshHistory();
      }
    }, 1600);
    return () => { cancelled = true; clearInterval(timer); };
  }, [activeIds, authHeaders, refreshHistory]);

  function handleApplyPreset(preset: AppliedPreset) {
    setText(preset.text);
    if (preset.styleId) setStyleId(preset.styleId);
    setModeId(preset.modeId);
    setTemplateId(preset.templateId);
    setPresetLabel(preset.label);
    setError(null);
    setToast(`已套用「${preset.label}」，改好【】里的内容即可生成`);
    setTimeout(() => setToast(null), 4000);
  }

  async function handleUploadScene(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file || mediaIds.length >= 10) return;
    setUploading(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiFetch<{ media_id: string }>("/api/upload_scene_media", {
        method: "POST", headers: authHeaders, body: fd,
      });
      setMediaIds((prev) => [...prev, res.media_id]);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleUploadPortrait(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiFetch<{ portrait_id: string; matting_applied: boolean }>("/api/upload_portrait", {
        method: "POST", headers: authHeaders, body: fd,
      });
      setPortraitId(res.portrait_id);
      setToast(res.matting_applied ? "人像已上传并完成抠图" : "人像已上传（未做抠图，直接使用原图）");
      setTimeout(() => setToast(null), 4000);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleGenerate() {
    const lines = batchMode
      ? text.split("\n").map((l) => l.trim()).filter(Boolean).slice(0, 10)
      : [];
    if (batchMode ? lines.length === 0 : !text.trim()) {
      setError("请先填写文案");
      return;
    }
    // 动态定价下真实扣费是后端按篇幅估算的，"条数"只是下限；用试算值做余额预检
    const cost = quote?.credits ?? (batchMode ? lines.length : 1);
    if (credits < cost) {
      setTopUpOpen(true);
      return;
    }
    setSubmitting(true);
    setError(null);
    const payload = {
      style_id: styleId,
      mode_id: modeId,
      template_id: templateId,
      voice,
      speech_rate: speechRate,
      scene_media_ids: mediaIds.length ? mediaIds : undefined,
      portrait_id: portraitId,
    };
    try {
      if (batchMode) {
        const res = await apiFetch<{ task_ids: string[]; credits_used: number; credits_estimated?: boolean; rejected: { index: number; reason: string }[] }>(
          "/api/generate/batch",
          {
            method: "POST",
            headers: { "Content-Type": "application/json", ...authHeaders },
            body: JSON.stringify({ ...payload, texts: lines }),
          }
        );
        setCredits((c) => Math.max(0, c - res.credits_used));
        setActiveIds((ids) => [...ids, ...res.task_ids]);
        setTasks((prev) => [
          ...res.task_ids.map((id, i) => ({
            task_id: id, text: lines[i], style_id: styleId, mode_id: modeId, template_id: templateId,
            status: "pending" as const, created_at: Date.now() / 1000, batch: true,
          })),
          ...prev,
        ]);
        setToast(`已提交 ${res.task_ids.length} 条任务${res.rejected.length ? `，${res.rejected.length} 条未通过` : ""}`
          + (res.credits_estimated ? `；预扣 ${res.credits_used} 积分，跑完多退少补` : ""));
      } else {
        const res = await apiFetch<{ task_id: string; credits_used: number; credits_estimated?: boolean }>("/api/generate", {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders },
          body: JSON.stringify({ ...payload, text: text.trim() }),
        });
        setCredits((c) => Math.max(0, c - res.credits_used));
        if (res.credits_estimated) {
          setToast(`已提交，预扣 ${res.credits_used} 积分；跑完按实测用量多退少补`);
        }
        setActiveIds((ids) => [...ids, res.task_id]);
        setTasks((prev) => [{
          task_id: res.task_id, text: text.trim(), style_id: styleId, mode_id: modeId,
          template_id: templateId, status: "pending", created_at: Date.now() / 1000,
        }, ...prev]);
        setView("tasks");
      }
      setTimeout(() => setToast(null), 4000);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSubmitting(false);
    }
  }

  const lineCount = batchMode ? text.split("\n").map((l) => l.trim()).filter(Boolean).slice(0, 10).length : 1;
  const cost = quote?.credits ?? lineCount;
  const activeCount = tasks.filter((t) => t.status === "pending" || t.status === "running").length;
  const system = data?.system;

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="brand">
          <div className="brand-mark">AI</div>
          <div>
            <h1>一句话成片</h1>
            <p>口播视频工作台</p>
          </div>
        </div>
        <div className="header-right">
          <ThemeSwitcher />
          <button type="button" className="credits-pill" onClick={() => setTopUpOpen(true)}>
            ⚡ {credits} 次
          </button>
        </div>
      </header>

      <nav className="top-nav">
        <button type="button" className={view === "create" ? "active" : ""} onClick={() => setView("create")}>
          单条创作
        </button>
        <button
          type="button"
          className={view === "talking_head" ? "active" : ""}
          onClick={() => setView("talking_head")}
        >
          真人口播
        </button>
        <button type="button" className={view === "factory" ? "active" : ""} onClick={() => setView("factory")}>
          日产100条
        </button>
        <button type="button" className={view === "tasks" ? "active" : ""} onClick={() => setView("tasks")}>
          任务{activeCount > 0 ? ` (${activeCount})` : ""}
        </button>
        <button type="button" className="nav-right" onClick={onLogout}>退出</button>
      </nav>

      <div className="content">
        {loadError && <div className="inline-error">{loadError}</div>}
        {toast && <div className="inline-success">{toast}</div>}

        {view === "create" ? (
          <>
            <SourcePicker
              token={token}
              templates={data?.templates || []}
              skills={data?.skills || []}
              onApply={handleApplyPreset}
            />

            <section className="card">
              <div className="section-head">
                <div>
                  <span className="step-badge">02</span>
                  <h2>编辑文案与成片设置</h2>
                </div>
                {presetLabel && <span className="preset-tag">来自 {presetLabel}</span>}
              </div>

              <textarea
                value={text}
                maxLength={600}
                onChange={(e) => setText(e.target.value)}
                placeholder={batchMode
                  ? "批量模式：每行一条文案，最多10条。\n例如：\n今天讲一个收纳小技巧...\n换季衣服怎么叠不占空间？"
                  : "粘贴或编辑你的口播文案，也可以直接用上面的行业模板一键填入..."}
              />
              <div className="composer-meta">
                <span>{batchMode ? `${cost}/10 条` : `${text.length}/600 字`}</span>
                <button type="button" className="link-btn" onClick={() => setBatchMode(!batchMode)}>
                  {batchMode ? "切回单条生成" : "批量模式（每行一条）"}
                </button>
              </div>

              <p className="field-label">画面风格</p>
              <div className="style-grid">
                {(data?.styles || []).map((s) => (
                  <button
                    key={s.style_id}
                    type="button"
                    className={`style-card ${styleId === s.style_id ? "selected" : ""}`}
                    onClick={() => setStyleId(s.style_id)}
                  >
                    <img src={`/style_previews/${s.style_id}.png`} alt={s.name} onError={(e) => {
                      (e.target as HTMLImageElement).style.display = "none";
                    }} />
                    <strong>{s.name}</strong>
                    <span>{s.description}</span>
                  </button>
                ))}
              </div>

              <button type="button" className="accordion-head" onClick={() => setAdvancedOpen(!advancedOpen)}>
                <span>高级设置（模式 / 音色 / 语速 / 素材）</span>
                <span>{advancedOpen ? "收起 ▲" : "展开 ▼"}</span>
              </button>
              {advancedOpen && (
                <div className="advanced">
                  <p className="field-label">创作模式</p>
                  <div className="chip-row">
                    {(data?.modes || []).map((m) => (
                      <button
                        key={m.mode_id}
                        type="button"
                        className={`chip ${modeId === m.mode_id ? "active" : ""}`}
                        onClick={() => setModeId(m.mode_id)}
                      >
                        {m.name}
                      </button>
                    ))}
                  </div>
                  {modeId && (
                    <p className="muted-xs">{(data?.modes || []).find((m) => m.mode_id === modeId)?.status_note}</p>
                  )}

                  <p className="field-label">配音音色</p>
                  <select value={voice || ""} onChange={(e) => setVoice(e.target.value || undefined)}>
                    <option value="">默认音色（晓晓）</option>
                    {(data?.voices || []).map((v) => (
                      <option key={v.voice_id} value={v.voice_id}>{v.name} · {v.language}</option>
                    ))}
                  </select>

                  <p className="field-label">语速：{speechRate.toFixed(1)}×</p>
                  <input type="range" min={0.5} max={2.0} step={0.1} value={speechRate}
                    onChange={(e) => setSpeechRate(parseFloat(e.target.value))} />

                  <p className="field-label">场景素材（选填，图片 · {mediaIds.length}/10）</p>
                  <input type="file" accept="image/*" onChange={handleUploadScene} disabled={uploading || mediaIds.length >= 10} />
                  {uploading && <p className="muted-xs">上传中...</p>}

                  <p className="field-label">人像照片（选填）</p>
                  <input type="file" accept="image/*" onChange={handleUploadPortrait} disabled={uploading} />
                  <p className="muted-xs">
                    {portraitId ? "已选人像；" : ""}仅作静态人像贴图展示，不是口型同步数字人。
                  </p>
                </div>
              )}

              {error && <div className="inline-error">{error}</div>}

              <button
                type="button"
                className="btn-primary cta"
                disabled={submitting || cost === 0}
                onClick={handleGenerate}
              >
                {submitting ? "提交中..." : credits < cost ? "额度不足，点此充值" : `生成视频 · 预计 ${cost} 次额度`}
              </button>
              {quote && (
                <p className="muted-xs" style={{ marginTop: 6 }}>
                  {lineCount > 1 ? `本次 ${lineCount} 条合计预计 ${quote.credits} 积分。` : ""}
                  {quote.note}
                </p>
              )}
            </section>

            <TaskCenter tasks={tasks.slice(0, 3)} onRefresh={refreshHistory} />
          </>
        ) : view === "talking_head" ? (
          <TalkingHeadPanel
            token={token}
            credits={credits}
            onCreditsChanged={setCredits}
            onTopUp={() => setTopUpOpen(true)}
          />
        ) : view === "factory" ? (
          <FactoryPanel
            token={token}
            bootstrap={data}
            credits={credits}
            tasks={tasks}
            onCreditsChanged={setCredits}
            onTopUp={() => setTopUpOpen(true)}
            onTasksCreated={(ids) => {
              setActiveIds((prev) => [...prev, ...ids]);
              refreshHistory();
            }}
          />
        ) : (
          <TaskCenter tasks={tasks} onRefresh={refreshHistory} />
        )}

        {system && <ComplianceBar system={system} />}
        <p className="footer-user">{email} · 累计生成 {data?.usage?.total_generations ?? "—"} 次</p>
      </div>

      {topUpOpen && data?.packages && (
        <TopUpSheet
          token={token}
          packages={data.packages}
          onCreditsUpdated={(c) => { setCredits(c); setLoadError(null); }}
          onClose={() => setTopUpOpen(false)}
        />
      )}
    </div>
  );
}
