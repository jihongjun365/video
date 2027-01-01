"use client";

import { useState } from "react";
import type { TaskView } from "@/lib/types";

const STATUS_LABEL: Record<string, string> = {
  pending: "排队中",
  running: "生成中",
  done: "已完成",
  failed: "失败",
};

function StatusChip({ status }: { status: TaskView["status"] }) {
  const key = status || "pending";
  return <span className={`status-chip ${key}`}>{STATUS_LABEL[key] || key}</span>;
}

function TaskCard({ task, highlight }: { task: TaskView; highlight?: boolean }) {
  const [showVideo, setShowVideo] = useState(false);
  return (
    <div className={`task-card ${highlight ? "task-highlight" : ""}`}>
      <div className="task-head">
        <StatusChip status={task.status} />
        <span className="muted-xs">{task.created_at ? new Date(task.created_at * 1000).toLocaleString() : "刚刚"}</span>
      </div>
      <p className="task-text">{(task.text || "").slice(0, 60)}{(task.text || "").length > 60 ? "..." : ""}</p>
      {task.status === "failed" && <div className="inline-error">{task.error || "生成失败"}</div>}
      {(task.status === "pending" || task.status === "running") && (
        <div className="progress-hint">配音 → 渲染画面 → 编码导出，请稍候…</div>
      )}
      {task.billing && (
        <div className="meta-row" style={{ marginTop: 6 }}>
          <span>
            积分：预扣 {task.billing.charged ?? "?"}
            {typeof task.billing.credits === "number" && task.billing.credits !== task.billing.charged
              ? ` → 实际 ${task.billing.credits}`
              : ""}
            {task.billing.refunded ? `（已退 ${task.billing.refunded}）` : ""}
            {task.billing.surcharged ? `（已补扣 ${task.billing.surcharged}）` : ""}
          </span>
          {typeof task.billing.cost_yuan === "number" && <span>实测成本 ¥{task.billing.cost_yuan.toFixed(3)}</span>}
          {task.billing.note && <span className="warn-text">{task.billing.note}</span>}
        </div>
      )}
      {task.media_expired && (
        <div className="inline-error">
          成片已过期：文件按保留期清理了（任务记录与账单仍保留）。需要长期保存的话，请在下一次生成后及时下载。
        </div>
      )}
      {task.status === "done" && task.video_url && (
        <div style={{ marginTop: 8 }}>
          <div className="task-actions">
            <button type="button" className="btn-secondary small" onClick={() => setShowVideo(!showVideo)}>
              {showVideo ? "收起预览" : "预览视频"}
            </button>
            <a className="btn-secondary small" href={task.video_url} download>
              下载 MP4
            </a>
          </div>
          {showVideo && <video src={task.video_url} controls playsInline />}
          <div className="meta-row">
            <span>含「AI生成」标识</span>
            {task.is_real_tts === false && <span className="warn-text">静音占位（未接入真实配音）</span>}
            {task.tts_provider && task.tts_provider !== "silence_fallback" && <span>配音：{task.tts_provider}</span>}
            {task.qc?.resolution && <span>{task.qc.resolution}{typeof task.qc.duration_sec === "number" ? ` · ${task.qc.duration_sec.toFixed(1)}s` : ""}</span>}
          </div>
        </div>
      )}
    </div>
  );
}

/** 步骤三：当前任务 + 历史记录统一视图，批量与单条一视同仁 */
export default function TaskCenter({
  tasks,
  onRefresh,
}: {
  tasks: TaskView[];
  onRefresh: () => void;
}) {
  const active = tasks.filter((t) => t.status === "pending" || t.status === "running");
  const finished = tasks.filter((t) => t.status === "done" || t.status === "failed");

  return (
    <section className="card">
      <div className="section-head">
        <div>
          <span className="step-badge">03</span>
          <h2>任务与成片</h2>
        </div>
        <button type="button" className="link-btn" onClick={onRefresh}>刷新</button>
      </div>
      {tasks.length === 0 && (
        <p className="muted-xs" style={{ margin: 0 }}>
          还没有生成记录。选个模板、改好文案，点下方按钮即可开始。
        </p>
      )}
      {active.length > 0 && (
        <>
          <p className="group-label">进行中（{active.length}）</p>
          {active.map((t) => <TaskCard key={t.task_id} task={t} highlight />)}
        </>
      )}
      {finished.length > 0 && (
        <>
          <p className="group-label">最近成片（{finished.length}）</p>
          {finished.slice(0, 10).map((t) => <TaskCard key={t.task_id} task={t} />)}
        </>
      )}
    </section>
  );
}
