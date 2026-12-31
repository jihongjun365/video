"use client";

export default function VideoResult({
  videoUrl,
  qc,
  isRealTts,
}: {
  videoUrl: string;
  qc?: {
    pass: boolean;
    issues: string[];
    duration_sec: number;
    resolution: string;
    tts?: { provider?: string | null; is_real?: boolean; error?: string | null; attempts?: string[] } | null;
  } | null;
  isRealTts?: boolean | null;
}) {
  return (
    <div>
      <video src={videoUrl} controls playsInline />
      <a href={videoUrl} download>
        <button className="primary" style={{ marginTop: 12 }}>
          下载视频
        </button>
      </a>
      {qc && (
        <div className="qc-note">
          分辨率 {qc.resolution} · 时长 {qc.duration_sec.toFixed(1)}s
          {qc.pass ? " · 编码参数达标" : ` · 提示: ${qc.issues.join("; ")}`}
          {isRealTts === false && " · 当前为占位静音配音（真实TTS 全部失败）"}
        </div>
      )}
      {isRealTts === false && qc?.tts?.error && (
        <div className="qc-note warn-text" style={{ marginTop: 8 }}>
          <strong>为什么没有声音：</strong>
          {qc.tts.error}
        </div>
      )}
    </div>
  );
}
