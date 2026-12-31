"use client";

import { useState } from "react";

export default function ExtractPanel({ onExtracted }: { onExtracted: (caption: string) => void }) {
  const [shareText, setShareText] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ platform: string; caption: string; video_url?: string } | null>(null);

  async function handleExtract() {
    if (!shareText.trim()) return;
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      const res = await fetch("/api/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ share_text: shareText }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "提取失败");
      }
      setResult(data);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="status-box" style={{ marginTop: 0, marginBottom: 20 }}>
      <p style={{ margin: "0 0 8px", fontWeight: 600, color: "var(--text)" }}>
        从抖音/快手/视频号提取爆款文案
      </p>
      <textarea
        placeholder="粘贴抖音App分享出来的文本（含链接），例如：0.00 复制打开抖音，看看...  https://v.douyin.com/xxxx/"
        value={shareText}
        onChange={(e) => setShareText(e.target.value)}
        style={{ minHeight: 70, fontSize: 13 }}
      />
      <button
        className="primary"
        style={{ marginTop: 8, padding: "10px" }}
        disabled={loading || !shareText.trim()}
        onClick={handleExtract}
      >
        {loading ? "提取中..." : "提取文案"}
      </button>

      {error && <p style={{ color: "#ff7b72", fontSize: 13, marginTop: 8 }}>{error}</p>}

      {result && (
        <div style={{ marginTop: 10 }}>
          <p style={{ fontSize: 13, color: "var(--muted)" }}>
            已提取（{result.platform}）：{result.caption}
          </p>
          <button
            className="primary"
            style={{ marginTop: 6, padding: "8px", fontSize: 13 }}
            onClick={() => onExtracted(result.caption)}
          >
            用这段文案生成我的视频
          </button>
        </div>
      )}
    </div>
  );
}
