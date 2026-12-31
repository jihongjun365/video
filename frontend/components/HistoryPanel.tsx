"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

type HistoryItem = {
  task_id: string;
  text: string;
  style_id: string;
  created_at: number;
  video_url: string | null;
};

export default function HistoryPanel({ token }: { token: string }) {
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    apiFetch("/api/history", { headers: { Authorization: `Bearer ${token}` } })
      .then((data) => setItems(data.history || []))
      .catch(() => setItems([]));
  }, [open, token]);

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
          {items.length === 0 && <p style={{ fontSize: 13, color: "var(--muted)" }}>暂无历史记录</p>}
          {items.map((item) => (
            <div key={item.task_id} style={{ padding: "8px 0", borderBottom: "1px solid #263140" }}>
              <p style={{ fontSize: 13, margin: 0 }}>
                {item.text.slice(0, 30)}
                {item.text.length > 30 ? "..." : ""}
              </p>
              <p style={{ fontSize: 12, color: "var(--muted)", margin: "4px 0" }}>
                {item.style_id} · {new Date(item.created_at * 1000).toLocaleString()}
              </p>
              {item.video_url ? (
                <a href={item.video_url} style={{ color: "var(--accent-2)", fontSize: 12 }} target="_blank">
                  查看/下载视频
                </a>
              ) : (
                <span style={{ fontSize: 12, color: "var(--muted)" }}>（未生成成功或已过期）</span>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
