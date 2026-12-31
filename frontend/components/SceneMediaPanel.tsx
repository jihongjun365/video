"use client";

import { useState } from "react";

export default function SceneMediaPanel({
  token,
  onMediaIdsChange,
}: {
  token: string;
  onMediaIdsChange: (ids: string[]) => void;
}) {
  const [mediaIds, setMediaIds] = useState<string[]>([]);
  const [uploading, setUploading] = useState(false);

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file || mediaIds.length >= 10) return; // 对应截图"最多10个"的限制
    setUploading(true);
    try {
      const formData = new FormData();
      formData.append("file", file);
      const res = await fetch("/api/upload_scene_media", {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        body: formData,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "上传失败");
      const updated = [...mediaIds, data.media_id];
      setMediaIds(updated);
      onMediaIdsChange(updated);
    } catch (err: any) {
      alert(err.message);
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  return (
    <div style={{ marginBottom: 16 }}>
      <p style={{ fontSize: 13, margin: "0 0 6px" }}>
        场景素材（选填，仅支持图片）· {mediaIds.length} / 10
      </p>
      <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 8px" }}>
        上传门店/产品/场景照片作为背景，"动效解说"模式适用。暂不支持视频素材上传（见后端说明）。
      </p>
      <input type="file" accept="image/*" onChange={handleUpload} disabled={uploading || mediaIds.length >= 10} />
      {uploading && <p style={{ fontSize: 12, color: "var(--muted)" }}>上传中...</p>}
    </div>
  );
}
