"use client";

import { useState } from "react";

type BatchSummary = {
  task_ids: string[];
  credits_used: number;
  rejected: { index: number; reason: string }[];
};

/** P1 批量生成：一行一条文案，最多10条，适合矩阵号/日更商家。 */
export default function BatchPanel({
  token,
  styleId,
  modeId,
  templateId,
  credits,
  onCreditsUsed,
}: {
  token: string;
  styleId: string;
  modeId?: string;
  templateId?: string;
  credits: number | null;
  onCreditsUsed: (count: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const [lines, setLines] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [summary, setSummary] = useState<BatchSummary | null>(null);
  const [doneCount, setDoneCount] = useState(0);

  const texts = lines.split("\n").map((l) => l.trim()).filter(Boolean);

  async function handleBatchSubmit() {
    if (!texts.length) return;
    setSubmitting(true);
    setError(null);
    setSummary(null);
    setDoneCount(0);
    try {
      const res = await fetch("/api/generate/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          texts: texts.slice(0, 10),
          style_id: styleId,
          mode_id: modeId || undefined,
          template_id: templateId || undefined,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "批量提交失败");
      setSummary(data);
      onCreditsUsed(data.credits_used);
      // 简单轮询已提交任务，给出完成数量提示（完整结果可在历史记录里查看/下载）
      if (data.task_ids?.length) {
        let round = 0;
        const timer = setInterval(async () => {
          const results = await Promise.all(
            data.task_ids.map((id: string) =>
              fetch(`/api/tasks/${id}`, { headers: { Authorization: `Bearer ${token}` } })
                .then((r) => (r.ok ? r.json() : null))
                .catch(() => null)
            )
          );
          const finished = results.filter((r) => r && (r.status === "done" || r.status === "failed")).length;
          setDoneCount(finished);
          round += 1;
          if (round > 120 || finished >= data.task_ids.length) clearInterval(timer);
        }, 2000);
      }
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="status-box" style={{ marginBottom: 20 }}>
      <p style={{ margin: 0, fontWeight: 600, color: "var(--text)" }}>
        批量生成（矩阵号 / 日更）
        <a
          href="#"
          style={{ color: "var(--accent-2)", fontSize: 13, marginLeft: 10, fontWeight: 400 }}
          onClick={(e) => { e.preventDefault(); setOpen(!open); }}
        >
          {open ? "收起" : "展开"}
        </a>
      </p>
      {open && (
        <div style={{ marginTop: 10 }}>
          <textarea
            placeholder={"每行一条文案，最多10条。例如：\n今天给大家讲一个收纳小技巧...\n换季衣服怎么叠不占空间？..."}
            value={lines}
            onChange={(e) => setLines(e.target.value)}
            style={{ minHeight: 100, fontSize: 13 }}
          />
          <p style={{ fontSize: 12, color: "var(--muted)", margin: "6px 0" }}>
            已填 {texts.length}/10 条 · 本次将消耗 {Math.min(texts.length, 10)} 次额度
            {credits !== null && ` · 当前余额 ${credits}`}
          </p>
          <button
            className="primary"
            style={{ padding: 10, fontSize: 14 }}
            disabled={submitting || !texts.length || (credits !== null && credits < Math.min(texts.length, 10))}
            onClick={handleBatchSubmit}
          >
            {submitting ? "提交中..." : "批量提交生成"}
          </button>
          {error && <p style={{ color: "#ff7b72", fontSize: 13, marginTop: 8 }}>{error}</p>}
          {summary && (
            <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 10, lineHeight: 1.6 }}>
              已创建 {summary.task_ids.length} 个任务（消耗 {summary.credits_used} 次额度），
              已完成 {doneCount}/{summary.task_ids.length}；成片请到「生成历史」查看下载。
              {summary.rejected.length > 0 && (
                <div style={{ color: "#ff7b72", marginTop: 4 }}>
                  未通过 {summary.rejected.length} 条：
                  {summary.rejected.map((r) => `第${r.index + 1}条(${r.reason})`).join("、")}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
