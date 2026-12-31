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
  fillers?: {
    preset: string;
    available: boolean;
    presets: Record<string, string>;
    reason: string | null;
  };
};

type TaskView = {
  task_id: string;
  status: "pending" | "running" | "done" | "failed";
  stage?: string | null;
  video_url?: string | null;
  error?: string | null;
  qc?: { talking_head?: Record<string, unknown> } | null;
};

const PRESET_LABELS: Record<string, string> = {
  gentle: "保守 · 只剪长停顿",
  standard: "标准 · 口播默认",
  aggressive: "激进 · 节奏型短视频",
};

/** 气口可视化：按比例画出"保留（绿）/ 剪掉（灰）"的时间轴，比只给一个百分比直观 */
function CutTimeline({ plan }: { plan: Plan }) {
  const total = Math.max(1, plan.source.duration_ms);
  const marks: { start: number; end: number; cut: boolean }[] = [];
  let cursor = 0;
  for (const gap of plan.silences) {
    if (gap.start_ms > cursor) marks.push({ start: cursor, end: gap.start_ms, cut: false });
    marks.push({ start: gap.start_ms, end: gap.end_ms, cut: true });
    cursor = Math.max(cursor, gap.end_ms);
  }
  if (cursor < total) marks.push({ start: cursor, end: total, cut: false });
  return (
    <div className="cut-timeline" title="绿色=保留，灰色=剪掉的气口">
      {marks.map((m, i) => (
        <span
          key={i}
          className={m.cut ? "seg cut" : "seg keep"}
          style={{ width: `${((m.end - m.start) / total) * 100}%` }}
        />
      ))}
    </div>
  );
}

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
  const [fillers, setFillers] = useState("safe");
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
        body: JSON.stringify({ source_id: sourceId, preset, burn_subtitles: burnSubtitles, fillers }),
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
        body: JSON.stringify({ source_id: sourceId, preset, burn_subtitles: burnSubtitles, fillers }),
      });
      onCreditsChanged(Math.max(0, credits - res.credits_used));
      setTask({ task_id: res.task_id, status: "pending" });
      pollTask(res.task_id);
    } catch (err: any) {
      setError(err.message);
      setRendering(false);
    }
  }

  async function handleDownloadSrt(taskId: string) {
    try {
      // 下载要走 Authorization 头，浏览器直接点 <a href> 带不上 token，
      // 所以先 fetch 成 blob 再触发下载
      const res = await fetch(`/api/tasks/${taskId}/subtitles`, { headers: authHeaders });
      if (!res.ok) {
        const body = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${taskId}.srt`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err: any) {
      setError(err.message);
    }
  }

  async function handleDeleteSource() {
    if (!sourceId) return;
    try {
      await apiFetch(`/api/talking_head/source/${sourceId}`, { method: "DELETE", headers: authHeaders });
      setSourceId(null);
      setFileName("");
      setPlan(null);
      setTask(null);
    } catch (err: any) {
      setError(err.message);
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
      {sourceId && (
        <p className="muted-xs">
          已上传：{fileName}（源片 ID {sourceId}）{" "}
          <button type="button" className="link-btn" onClick={handleDeleteSource}>
            删除原片
          </button>
        </p>
      )}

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

      <p className="field-label">口癖剔除（嗯/呃/那个/然后，需要语音识别）</p>
      <select value={fillers} onChange={(e) => { setFillers(e.target.value); setPlan(null); }}>
        {(plan?.fillers?.presets
          ? Object.entries(plan.fillers.presets)
          : [
              ["off", "不剔除"],
              ["safe", "只剪语气词（嗯/呃/啊），最安全"],
              ["standard", "safe + 停顿旁的「那个/这个/就是」"],
              ["aggressive", "standard + 话语标记（然后/其实/反正）"],
            ]
        ).map(([key, label]) => (
          <option key={key} value={key}>{label}</option>
        ))}
      </select>
      {plan?.fillers && !plan.fillers.available && (
        <p className="muted-xs">口癖剔除不可用：{plan.fillers.reason}</p>
      )}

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
          <CutTimeline plan={plan} />
          <p className="muted-xs">
            分辨率 {plan.source.width}×{plan.source.height} · {plan.source.fps.toFixed(1)}fps
            {plan.subtitle_available ? " · 会烧入字幕" : ` · 不加字幕（${plan.subtitle_reason || "不可用"}）`}
            {plan.fillers && plan.fillers.preset !== "off"
              ? ` · 口癖剔除：${plan.fillers.presets[plan.fillers.preset] || plan.fillers.preset}${plan.fillers.available ? "" : "（不可用）"}`
              : ""}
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
            任务 {task.task_id} ·{" "}
            {task.status === "done"
              ? "已完成"
              : task.status === "failed"
                ? "失败"
                : task.stage || "排队中"}
          </p>
          {task.status === "done" && task.video_url && (
            <>
              <video src={task.video_url} controls playsInline />
              <a className="btn-secondary small" href={task.video_url} download>
                下载成片
              </a>
              {Boolean((task.qc?.talking_head as any)?.subtitle?.burned) && (
                <button type="button" className="btn-secondary small" onClick={() => handleDownloadSrt(task.task_id)}>
                  下载 SRT 字幕
                </button>
              )}
            </>
          )}
          {task.qc?.talking_head && (
            <p className="muted-xs">
              剪掉 {(((task.qc.talking_head as any).cut_ratio ?? 0) * 100).toFixed(1)}%
              {" · "}
              口癖 {((task.qc.talking_head as any).fillers?.applied
                ? `已剔除 ${(task.qc.talking_head as any).fillers.detected} 处`
                : "未剔除")}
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
