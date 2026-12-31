"use client";

import { useEffect, useState } from "react";

type SkillInfo = {
  skill_id: string;
  name: string;
  scenario: string;
  recommended_style_id: string;
  recommended_mode_id: string;
  input_hint: string;
};

export default function VideoSkillPanel({
  token,
  onScriptReady,
}: {
  token: string;
  onScriptReady: (script: string, recommendedStyleId: string) => void;
}) {
  const [skills, setSkills] = useState<SkillInfo[]>([]);
  const [selectedSkill, setSelectedSkill] = useState<string | null>(null);
  const [keywords, setKeywords] = useState("");
  const [expanding, setExpanding] = useState(false);
  const [preview, setPreview] = useState<{ script: string; expanded: boolean } | null>(null);
  const [manualMode, setManualMode] = useState(false);

  useEffect(() => {
    fetch("/api/video_skills")
      .then((r) => r.json())
      .then((data) => setSkills(data.skills || []));
  }, []);

  async function handleExpand() {
    if (!selectedSkill || !keywords.trim()) return;
    setExpanding(true);
    setPreview(null);
    try {
      const res = await fetch("/api/expand_skill", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ skill_id: selectedSkill, user_input: keywords }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "扩写失败");
      setPreview(data);
    } catch (e: any) {
      alert(e.message);
    } finally {
      setExpanding(false);
    }
  }

  function handleConfirm() {
    if (!preview || !selectedSkill) return;
    const skill = skills.find((s) => s.skill_id === selectedSkill);
    onScriptReady(preview.script, skill?.recommended_style_id || "card_host");
  }

  if (manualMode) {
    return (
      <p style={{ fontSize: 13, color: "var(--muted)", marginBottom: 12 }}>
        已切换为手动模式，请直接在下方文案框里输入完整文案。
        <a href="#" style={{ color: "var(--accent-2)", marginLeft: 8 }} onClick={(e) => { e.preventDefault(); setManualMode(false); }}>
          改用AI视频技能
        </a>
      </p>
    );
  }

  return (
    <div className="status-box" style={{ marginBottom: 20 }}>
      <p style={{ margin: "0 0 10px", fontWeight: 600, color: "var(--text)" }}>
        第一步：选你要做的视频类型（不用自己写文案）
      </p>

      <div className="style-grid" style={{ marginBottom: 12 }}>
        {skills.map((s) => (
          <div
            key={s.skill_id}
            className={`style-card ${selectedSkill === s.skill_id ? "selected" : ""}`}
            onClick={() => {
              setSelectedSkill(s.skill_id);
              setPreview(null);
            }}
          >
            <h3>{s.name}</h3>
            <p>{s.scenario}</p>
          </div>
        ))}
      </div>

      {selectedSkill && (
        <>
          <textarea
            placeholder={skills.find((s) => s.skill_id === selectedSkill)?.input_hint || "填几个关键词即可"}
            value={keywords}
            onChange={(e) => setKeywords(e.target.value)}
            style={{ minHeight: 60, fontSize: 13 }}
          />
          <button
            className="primary"
            style={{ marginTop: 8, padding: 10 }}
            disabled={expanding || !keywords.trim()}
            onClick={handleExpand}
          >
            {expanding ? "AI生成文案中..." : "生成文案"}
          </button>
        </>
      )}

      {preview && (
        <div style={{ marginTop: 14 }}>
          <p style={{ fontSize: 13, color: "var(--muted)", margin: "0 0 6px" }}>
            {preview.expanded ? "AI已为你扩写好文案，可以直接使用：" : "【未启用AI扩写】当前只是把你的输入原样返回，建议把文案补充完整后再继续："}
          </p>
          <div style={{ background: "#0e141b", borderRadius: 10, padding: 12, fontSize: 13, marginBottom: 10 }}>
            {preview.script}
          </div>
          <button className="primary" style={{ padding: 10 }} onClick={handleConfirm}>
            用这段文案继续
          </button>
        </div>
      )}

      <p style={{ fontSize: 12, color: "var(--muted)", marginTop: 12 }}>
        也可以跳过这一步，
        <a href="#" style={{ color: "var(--accent-2)" }} onClick={(e) => { e.preventDefault(); setManualMode(true); }}>
          直接手动输入完整文案
        </a>
      </p>
    </div>
  );
}
