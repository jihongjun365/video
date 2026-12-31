"use client";

import { useEffect, useState } from "react";
import StyleSelector, { StyleInfo } from "@/components/StyleSelector";
import ExtractPanel from "@/components/ExtractPanel";
import VideoResult from "@/components/VideoResult";
import HistoryPanel from "@/components/HistoryPanel";
import PackagesPanel from "@/components/PackagesPanel";
import SceneMediaPanel from "@/components/SceneMediaPanel";
import VideoSkillPanel from "@/components/VideoSkillPanel";
import AuthPanel from "@/components/AuthPanel";
import TemplatePanel, { TemplateInfo } from "@/components/TemplatePanel";
import BatchPanel from "@/components/BatchPanel";
import { apiFetch } from "@/lib/api";

type TaskStatus = {
  task_id: string;
  status: "pending" | "running" | "done" | "failed";
  video_url?: string | null;
  error?: string | null;
  qc?: { pass: boolean; issues: string[]; duration_sec: number; resolution: string } | null;
  is_real_tts?: boolean | null;
  tts_provider?: string | null;
};

type SystemStatus = {
  moderation_professional: boolean;
  moderation_warning: string | null;
  tts_provider: string;
  ai_disclosure_text: string;
};

export default function HomePage() {
  const [styles, setStyles] = useState<StyleInfo[]>([]);
  const [styleId, setStyleId] = useState("card_host");
  const [text, setText] = useState("");
  const [speechRate, setSpeechRate] = useState(1.0); // 对应截图"1×"语速调节项
  const [sceneMediaIds, setSceneMediaIds] = useState<string[]>([]);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [task, setTask] = useState<TaskStatus | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [modeId, setModeId] = useState<string | undefined>(undefined);
  const [templateId, setTemplateId] = useState<string | undefined>(undefined);
  const [systemStatus, setSystemStatus] = useState<SystemStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  // 登录态：token 存在 localStorage，刷新页面后尝试恢复登录状态
  const [token, setToken] = useState<string | null>(null);
  const [userEmail, setUserEmail] = useState<string | null>(null);
  const [credits, setCredits] = useState<number | null>(null);
  const [authChecked, setAuthChecked] = useState(false);

  useEffect(() => {
    apiFetch("/api/styles")
      .then((data) => setStyles(data.styles || []))
      .catch((e) => { setStyles([]); setLoadError(`加载风格列表失败：${e.message}`); });
    apiFetch("/api/system/status")
      .then((data) => setSystemStatus(data))
      .catch(() => setSystemStatus(null));
  }, []);

  // 页面加载时，如果本地存了token，尝试用它换取当前用户信息（校验token是否仍然有效）
  useEffect(() => {
    const saved = localStorage.getItem("access_token");
    if (!saved) {
      setAuthChecked(true);
      return;
    }
    apiFetch("/api/auth/me", { headers: { Authorization: `Bearer ${saved}` } })
      .then((data) => {
        setToken(saved);
        setUserEmail(data.email);
        setCredits(data.credits);
      })
      .catch((e) => {
        if (e.status === 401) localStorage.removeItem("access_token");
        else setLoadError(`恢复登录状态失败：${e.message}`);
      })
      .finally(() => setAuthChecked(true));
  }, []);

  useEffect(() => {
    if (!taskId || !token) return;
    const timer = setInterval(async () => {
      try {
        const data: TaskStatus = await apiFetch(`/api/tasks/${taskId}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        setTask(data);
        if (data.status === "done" || data.status === "failed") {
          clearInterval(timer);
        }
      } catch (e: any) {
        setTask({ task_id: taskId, status: "failed", error: e.message });
        clearInterval(timer);
      }
    }, 1500);
    return () => clearInterval(timer);
  }, [taskId, token]);

  function handleAuthed(newToken: string, email: string, newCredits: number) {
    setToken(newToken);
    setUserEmail(email);
    setCredits(newCredits);
  }

  function handleLogout() {
    localStorage.removeItem("access_token");
    setToken(null);
    setUserEmail(null);
    setCredits(null);
  }

  async function handleGenerate() {
    if (!text.trim() || !token) return;
    setSubmitting(true);
    setTask(null);
    try {
      const data = await apiFetch("/api/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          text,
          style_id: styleId,
          mode_id: modeId,
          template_id: templateId,
          speech_rate: speechRate,
          scene_media_ids: sceneMediaIds.length > 0 ? sceneMediaIds : undefined,
        }),
      });
      setTaskId(data.task_id);
      setTask({ task_id: data.task_id, status: "pending" });
      setCredits((c) => (c !== null ? c - 1 : c)); // 乐观更新剩余额度，真实额度以 /api/auth/me 为准
    } catch (e: any) {
      setTask({ task_id: "", status: "failed", error: e.message });
    } finally {
      setSubmitting(false);
    }
  }

  if (!authChecked) {
    return <main className="page" />;
  }

  return (
    <main className="page">
      <h1>一句话生成口播视频</h1>
      <p className="subtitle">粘贴一段文案，选一种风格，AI 自动生成配音+画面+字幕</p>
      {loadError && <div className="status-box error" style={{ marginTop: 0, marginBottom: 16 }}>{loadError}</div>}

      {!token ? (
        <AuthPanel onAuthed={handleAuthed} />
      ) : (
        <>
          <div className="status-box" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span style={{ fontSize: 13 }}>
              {userEmail} · 剩余额度 {credits}
            </span>
            <a href="#" style={{ color: "var(--accent-2)", fontSize: 13 }} onClick={(e) => { e.preventDefault(); handleLogout(); }}>
              退出登录
            </a>
          </div>

          <PackagesPanel token={token} onCreditsUpdated={setCredits} />
          <HistoryPanel token={token} />

          <TemplatePanel
            onApply={(tpl: TemplateInfo) => {
              setText(tpl.script_starter);
              setStyleId(tpl.style_id);
              setModeId(tpl.mode_id);
              setTemplateId(tpl.template_id);
            }}
          />

          <VideoSkillPanel
            token={token}
            onScriptReady={(script, recommendedStyleId) => {
              setText(script);
              setStyleId(recommendedStyleId);
            }}
          />

          <ExtractPanel onExtracted={(caption) => setText(caption)} />

          <BatchPanel
            token={token}
            styleId={styleId}
            modeId={modeId}
            templateId={templateId}
            credits={credits}
            onCreditsUsed={(n) => setCredits((c) => (c !== null ? Math.max(0, c - n) : c))}
          />

          <textarea
            placeholder="用上面的「视频技能」或行业模板生成文案后会自动填到这里，也可以直接手动输入..."
            value={text}
            onChange={(e) => setText(e.target.value)}
            maxLength={600}
          />

          <StyleSelector styles={styles} selected={styleId} onSelect={setStyleId} />

          <div style={{ margin: "16px 0" }}>
            <label style={{ fontSize: 13, display: "block", marginBottom: 6 }}>
              语速：{speechRate.toFixed(1)}×
            </label>
            <input
              type="range"
              min={0.5}
              max={2.0}
              step={0.1}
              value={speechRate}
              onChange={(e) => setSpeechRate(parseFloat(e.target.value))}
              style={{ width: "100%" }}
            />
          </div>

          <SceneMediaPanel token={token} onMediaIdsChange={setSceneMediaIds} />

          <button
            className="primary"
            disabled={submitting || !text.trim() || (credits !== null && credits <= 0)}
            onClick={handleGenerate}
          >
            {submitting ? "提交中..." : credits !== null && credits <= 0 ? "额度已用完" : "生成视频"}
          </button>

          {task && (
            <div className={`status-box ${task.status === "failed" ? "error" : ""}`}>
              {task.status === "pending" && "任务已提交，排队中..."}
              {task.status === "running" && "正在生成：配音 -> 渲染画面 -> 导出视频，请稍候（通常几十秒到几分钟）..."}
              {task.status === "failed" && `生成失败: ${task.error}`}
              {task.status === "done" && task.video_url && (
                <VideoResult videoUrl={task.video_url} qc={task.qc} isRealTts={task.is_real_tts} />
              )}
            </div>
          )}

          <p className="qc-note" style={{ marginTop: 20 }}>
            合规说明：所有导出视频均含「{systemStatus?.ai_disclosure_text || "AI生成"}」显式标识与文件元数据隐式标识；
            「人像口播」为静态人像贴图，不是口型同步数字人。
            {systemStatus && !systemStatus.moderation_professional && (
              <> · {systemStatus.moderation_warning}</>
            )}
          </p>
        </>
      )}
    </main>
  );
}
