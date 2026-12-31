"use client";

/**
 * 真人口播「一键剪辑」面板。
 *
 * 和上面的文案创作是**两条不同的产品线**：
 * - 文案创作：给一句话，我们造一条视频（TTS + 逐帧渲染）；
 * - 真人口播：用户自己拍，我们只做两件事 —— 剪掉气口（静音）和生成/烧入字幕。
 *
 * 交互刻意压到三步：上传原片 → 看剪辑计划（不扣额度）→ 一键成片。
 * 能力不足（服务器没装 FFmpeg / 没中文字体 / 没有 ASR）时按钮直接禁用并说明原因，
 * 而不是让用户点了之后收到一个 500。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";

type Capabilities = {
  ready: boolean;
  ffmpeg: boolean;
  silencedetect: boolean;
  burn_subtitles: boolean;
  subtitle_font?: string | null;
  asr: { available: boolean; tinyasr: boolean; external_cmd: boolean };
  error?: string | null;
  presets: Record<string, string>;
};

type Plan = {
  source: { duration_ms: number; width: number; height: number; fps: number };
  keeps: { start_ms: number; end_ms: number }[];
  silences: { start_ms: number; end_ms: number }[];
  kept_ms: number;
  cut_ratio: number;
  cut_count: number;
  subtitle_available: boolean;
  subtitle_reason: string | null;
};

type TaskView = {
  task_id: string;
  status: "pending" | "running" | "done" | "failed";
  video_url?: string | null;
  error?: string | null;
  qc?: { talking_head?: Record<string, unknown> } | null;
};

const PRESET_LABELS: Record<string, string> = {
  gentle: "保守 · 只剪长停顿",
  standard: "标准 · 口播默认",
  aggressive: "激进 · 节奏型短视频",
};

function formatMs(ms: number) {
  const total = Math.max(0, ms) / 1000;
  const minutes = Math.floor(total / 60);
  const seconds = (total % 60).toFixed(1);
  return minutes > 0 ? `${minutes}分${seconds}秒` : `${seconds}秒`;
}

export default function TalkingHeadPanel({
  token,
  credits,
  onCreditsChanged,
  onTopUp,
}: {
  token: string;
  credits: number;
  onCreditsChanged: (next: number) => void;
  onTopUp: () => void;
}) {
  const [caps, setCaps] = useState<Capabilities | null>(null);
  const [capsError, setCapsError] = useState<string | null>(null);
  const [sourceId, setSourceId] = useState<string | null>(null);
  const [fileName, setFileName] = useState<string>("");
  const [preset, setPreset] = useState("standard");
  const [burnSubtitles, setBurnSubtitles] = useState(true);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [uploading, setUploading] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [task, setTask] = useState<TaskView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const authHeaders = { Authorization: `Bearer ${token}` };

  useEffect(() => {
    apiFetch<Capabilities>("/api/talking_head/capabilities", { headers: authHeaders })
      .then(setCaps)
      .catch((e: any) => setCapsError(e.message));
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  const pollTask = useCallback(
    (taskId: string) => {
      if (pollRef.current) clearInterval(pollRef.current);
      pollRef.current = setInterval(async () => {
        try {
          const next = await apiFetch<TaskView>(`/api/tasks/${taskId}`, { headers: authHeaders });
          setTask(next);
          if (next.status === "done" || next.status === "failed") {
            if (pollRef.current) clearInterval(pollRef.current);
            pollRef.current = null;
            setRendering(false);
            if (next.status === "failed") setError(next.error || "剪辑失败");
          }
        } catch (e: any) {
          setError(e.message);
        }
      }, 1600);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [token]
  );

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    setPlan(null);
    setTask(null);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiFetch<{ source_id: string; filename: string }>("/api/talking_head/upload", {
        method: "POST",
        headers: authHeaders,
        body: fd,
      });
      setSourceId(res.source_id);
      setFileName(res.filename);
    } catch (err: any) {
      setError(err.message);
      setSourceId(null);
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleAnalyze() {
    if (!sourceId) return;
    setAnalyzing(true);
    setError(null);
    try {
      const next = await apiFetch<Plan>("/api/talking_head/plan", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders },
        body: JSON.stringify({ source_id: sourceId, preset, burn_subtitles: burnSubtitles }),
      });
      setPlan(next);
    } catch (err: any) {
      setError(err.message);
    } finally {
      setAnalyzing(false);
    }
  }

  async function handleRender() {
    if (!sourceId) return;
    if (credits < 1) {
      onTopUp();
      return;
    }
    setRendering(true);
    setError(null);
    setTask(null);
    try {
      const res = await apiFetch<{ task_id: string; credits_used: number }>("/api/talking_head/render", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders },
        body: JSON.stringify({ source_id: sourceId, preset, burn_subtitles: burnSubtitles }),
      });
      onCreditsChanged(Math.max(0, credits - res.credits_used));
      setTask({ task_id: res.task_id, status: "pending" });
      pollTask(res.task_id);
    } catch (err: any) {
      setError(err.message);
      setRendering(false);
    }
  }

  const ready = Boolean(caps?.ready);
  const canBurnSubtitles = Boolean(caps?.burn_subtitles && caps?.asr?.available);

  return (
    <section className="card">
      <div className="section-head">
        <div>
          <span className="step-badge">口播</span>
          <h2>真人口播 · 一键剪辑</h2>
        </div>
      </div>
      <p className="muted-xs">
        上传你自己拍的视频，自动剪掉换气/静音（气口），有语音识别时同时生成并烧入字幕。
        成片仍带「AI 生成」标识元数据，导出后可直接发布。
      </p>

      {capsError && <div className="inline-error">无法读取剪辑能力：{capsError}</div>}

      {caps && !ready && (
        <div className="inline-error">
          这台服务器还不能做一键剪辑：{caps.error || "缺少 FFmpeg 的 silencedetect 滤镜"}。
          请在服务器上装完整 FFmpeg（<code>apt-get install -y ffmpeg fonts-noto-cjk</code>）后重启后端，
          自检命令见 DEPLOYMENT.md『真人口播』一节。
        </div>
      )}

      <p className="field-label">01 · 上传原片（MP4 / MOV，竖屏或横屏都行）</p>
      <input
        type="file"
        accept="video/mp4,video/quicktime,video/x-matroska,video/webm"
        onChange={handleUpload}
        disabled={uploading || !ready}
      />
      {uploading && <p className="muted-xs">上传中…</p>}
      {sourceId && <p className="muted-xs">已上传：{fileName}（源片 ID {sourceId}）</p>}

      <p className="field-label">02 · 剪多狠</p>
      <div className="chip-row">
        {Object.keys(PRESET_LABELS).map((key) => (
          <button
            key={key}
            type="button"
            className={`chip ${preset === key ? "active" : ""}`}
            onClick={() => {
              setPreset(key);
              setPlan(null);
            }}
          >
            {PRESET_LABELS[key]}
          </button>
        ))}
      </div>
      {caps?.presets?.[preset] && <p className="muted-xs">{caps.presets[preset]}</p>}

      <label className="muted-xs" style={{ display: "block", marginTop: 8 }}>
        <input
          type="checkbox"
          checked={burnSubtitles}
          disabled={!canBurnSubtitles}
          onChange={(e) => {
            setBurnSubtitles(e.target.checked);
            setPlan(null);
          }}
        />{" "}
        自动生成并烧入字幕
        {!canBurnSubtitles && (
          <span>
            {" "}
            —— 不可用：{!caps?.burn_subtitles ? "FFmpeg 未编译 libass" : "未配置语音识别（TinyASR 或 TALKING_HEAD_ASR_CMD）"}
          </span>
        )}
      </label>

      <div className="chip-row" style={{ marginTop: 12 }}>
        <button type="button" className="btn-secondary" disabled={!sourceId || analyzing} onClick={handleAnalyze}>
          {analyzing ? "分析中…" : "先看剪辑计划（不扣额度）"}
        </button>
      </div>

      {plan && (
        <div className="plan-summary">
          <p>
            原片 {formatMs(plan.source.duration_ms)} → 剪后 <strong>{formatMs(plan.kept_ms)}</strong>
            （剪掉 {(plan.cut_ratio * 100).toFixed(1)}%，{plan.silences.length} 个气口 / {plan.cut_count} 刀）
          </p>
          <p className="muted-xs">
            分辨率 {plan.source.width}×{plan.source.height} · {plan.source.fps.toFixed(1)}fps
            {plan.subtitle_available ? " · 会烧入字幕" : ` · 不加字幕（${plan.subtitle_reason || "不可用"}）`}
          </p>
        </div>
      )}

      {error && <div className="inline-error">{error}</div>}

      <button
        type="button"
        className="btn-primary cta"
        disabled={!sourceId || rendering || !ready}
        onClick={handleRender}
      >
        {rendering
          ? "剪辑中…"
          : credits < 1
            ? "额度不足，点此充值"
            : "一键成片 · 消耗 1 次额度"}
      </button>

      {task && (
        <div className="task-card">
          <p>
            任务 {task.task_id} · {task.status === "done" ? "已完成" : task.status === "failed" ? "失败" : "处理中"}
          </p>
          {task.status === "done" && task.video_url && (
            <>
              <video src={task.video_url} controls playsInline />
              <a className="btn-secondary small" href={task.video_url} download>
                下载成片
              </a>
            </>
          )}
          {task.qc?.talking_head && (
            <p className="muted-xs">
              剪掉 {(((task.qc.talking_head as any).cut_ratio ?? 0) * 100).toFixed(1)}%
              {" · "}
              字幕 {((task.qc.talking_head as any).subtitle?.burned ? "已烧入" : "未烧入")}
              {((task.qc.talking_head as any).subtitle?.reason
                ? `（${(task.qc.talking_head as any).subtitle.reason}）`
                : "")}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
