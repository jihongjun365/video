"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

type HistoryItem = {
  task_id: string;
  text: string;
  style_id: string;
  created_at: number;
  status?: string;
  video_url: string | null;
};

export default function HistoryPanel({ token }: { token: string }) {
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [open, setOpen] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = () =>
    apiFetch("/api/history", { headers: { Authorization: `Bearer ${token}` } })
      .then((data) => setItems(data.history || []))
      .catch(() => setItems([]));

  useEffect(() => {
    if (!open) return;
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, token]);

  async function handleDelete(item: HistoryItem) {
    if (!window.confirm("删除后视频文件与记录都会移除，且不可恢复（额度不退）。确定删除？")) return;
    setDeleting(item.task_id);
    setMessage(null);
    try {
      await apiFetch(`/api/tasks/${item.task_id}`, {
        method: "DELETE",
        headers: { Authorization: `Bearer ${token}` },
      });
      setItems((prev) => prev.filter((it) => it.task_id !== item.task_id));
      setMessage("已删除该视频及其记录");
    } catch (e: any) {
      setMessage(e.message || "删除失败");
    } finally {
      setDeleting(null);
    }
  }

  return (
    <div style={{ marginBottom: 20 }}>
      <a
        href="#"
        style={{ color: "var(--accent-2)", fontSize: 13 }}
        onClick={(e) => {
          e.preventDefault();
          setOpen(!open);
        }}
      >
        {open ? "收起历史记录" : "查看历史生成记录"}
      </a>

      {open && (
        <div className="status-box" style={{ marginTop: 8 }}>
          {message && (
            <p style={{ fontSize: 12, color: "var(--accent-2)", margin: "0 0 8px" }}>{message}</p>
          )}
          {items.length === 0 && <p style={{ fontSize: 13, color: "var(--muted)" }}>暂无历史记录</p>}
          {items.map((item) => (
            <div key={item.task_id} style={{ padding: "8px 0", borderBottom: "1px solid var(--line)" }}>
              <p style={{ fontSize: 13, margin: 0 }}>
                {item.text.slice(0, 30)}
                {item.text.length > 30 ? "..." : ""}
              </p>
              <p style={{ fontSize: 12, color: "var(--muted)", margin: "4px 0" }}>
                {item.style_id} · {new Date(item.created_at * 1000).toLocaleString()}
                {item.status === "failed" && " · 生成失败（额度已退）"}
              </p>
              <div style={{ display: "flex", gap: 12, alignItems: "center" }}>
                {item.video_url ? (
                  <a href={item.video_url} style={{ color: "var(--accent-2)", fontSize: 12 }} target="_blank">
                    查看/下载视频
                  </a>
                ) : (
                  <span style={{ fontSize: 12, color: "var(--muted)" }}>（未生成成功或已过期）</span>
                )}
                <button
                  type="button"
                  className="link-btn danger"
                  style={{ fontSize: 12, color: "var(--danger)", background: "none", border: "none", cursor: "pointer", padding: 0 }}
                  disabled={deleting === item.task_id}
                  onClick={() => handleDelete(item)}
                >
                  {deleting === item.task_id ? "删除中…" : "删除"}
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
