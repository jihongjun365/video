"use client";

import { useEffect, useState } from "react";
import StyleSelector, { StyleInfo } from "@/components/StyleSelector";
import VideoResult from "@/components/VideoResult";

type TaskStatus = {
  task_id: string;
  status: "pending" | "running" | "done" | "failed";
  video_url?: string | null;
  error?: string | null;
  qc?: { pass: boolean; issues: string[]; duration_sec: number; resolution: string } | null;
  is_real_tts?: boolean | null;
};

export default function HomePage() {
  const [styles, setStyles] = useState<StyleInfo[]>([]);
  const [styleId, setStyleId] = useState("card_host");
  const [text, setText] = useState("");
  const [taskId, setTaskId] = useState<string | null>(null);
  const [task, setTask] = useState<TaskStatus | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    fetch("/api/styles")
      .then((r) => r.json())
      .then((data) => setStyles(data.styles || []))
      .catch(() => setStyles([]));
  }, []);

  // 轮询任务状态：MVP简化方案，用短间隔轮询代替WebSocket推送
  useEffect(() => {
    if (!taskId) return;
    const timer = setInterval(async () => {
      const res = await fetch(`/api/tasks/${taskId}`);
      if (!res.ok) return;
      const data: TaskStatus = await res.json();
      setTask(data);
      if (data.status === "done" || data.status === "failed") {
        clearInterval(timer);
      }
    }, 1500);
    return () => clearInterval(timer);
  }, [taskId]);

  async function handleGenerate() {
    if (!text.trim()) return;
    setSubmitting(true);
    setTask(null);
    try {
      const res = await fetch("/api/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, style_id: styleId }),
      });
      if (!res.ok) {
        const err = await res.json();
        throw new Error(err.detail || "生成请求失败");
      }
      const data = await res.json();
      setTaskId(data.task_id);
      setTask({ task_id: data.task_id, status: "pending" });
    } catch (e: any) {
      setTask({ task_id: "", status: "failed", error: e.message });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="page">
      <h1>一句话生成口播视频</h1>
      <p className="subtitle">粘贴一段文案，选一种风格，AI 自动生成配音+画面+字幕</p>

      <textarea
        placeholder="在这里粘贴你的文案，比如一段知识讲解、一条观点表达..."
        value={text}
        onChange={(e) => setText(e.target.value)}
        maxLength={600}
      />

      <StyleSelector styles={styles} selected={styleId} onSelect={setStyleId} />

      <button className="primary" disabled={submitting || !text.trim()} onClick={handleGenerate}>
        {submitting ? "提交中..." : "生成视频"}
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
    </main>
  );
}
