"use client";

import { useState } from "react";
import { apiFetch } from "@/lib/api";
import type { AppliedPreset, SkillInfo, TemplateInfo } from "@/lib/types";

type SourceTab = "template" | "skill" | "extract" | "manual";

const TABS: { id: SourceTab; label: string; hint: string }[] = [
  { id: "template", label: "行业模板", hint: "一键套用话术+风格" },
  { id: "skill", label: "AI 扩写", hint: "几个关键词扩成文案" },
  { id: "extract", label: "爆款拆解", hint: "粘贴抖音分享链接" },
  { id: "manual", label: "自己写", hint: "直接编辑下方文案" },
];

type ExtractResult = {
  platform: string;
  caption: string;
  structure?: {
    hook: string;
    points: string[];
    cta: string;
    originality_notice: string;
  } | null;
};

/** 步骤一：内容来源互斥选择，避免旧版四个"第一步"同时堆在页面上 */
export default function SourcePicker({
  token,
  templates,
  skills,
  onApply,
}: {
  token: string;
  templates: TemplateInfo[];
  skills: SkillInfo[];
  onApply: (preset: AppliedPreset) => void;
}) {
  const [tab, setTab] = useState<SourceTab>("template");
  const [selectedTemplate, setSelectedTemplate] = useState<string | null>(templates[0]?.template_id || null);
  const [selectedSkill, setSelectedSkill] = useState<string | null>(null);
  const [keywords, setKeywords] = useState("");
  const [skillPreview, setSkillPreview] = useState<{ script: string; expanded: boolean } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [shareText, setShareText] = useState("");
  const [extractResult, setExtractResult] = useState<ExtractResult | null>(null);

  const effectiveTemplate = selectedTemplate ?? templates[0]?.template_id ?? null;
  const activeTemplate = templates.find((t) => t.template_id === effectiveTemplate);
  const activeSkill = skills.find((s) => s.skill_id === selectedSkill);

  async function handleExpandSkill() {
    if (!selectedSkill || !keywords.trim()) return;
    setLoading(true);
    setError(null);
    setSkillPreview(null);
    try {
      const data = await apiFetch<{ script: string; expanded: boolean }>("/api/expand_skill", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ skill_id: selectedSkill, user_input: keywords }),
      });
      setSkillPreview(data);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleExtract() {
    if (!shareText.trim()) return;
    setLoading(true);
    setError(null);
    setExtractResult(null);
    try {
      const data = await apiFetch<ExtractResult>("/api/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ share_text: shareText }),
      });
      setExtractResult(data);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <section className="card">
      <div className="section-head">
        <div>
          <span className="step-badge">01</span>
          <h2>选内容来源</h2>
        </div>
        <span className="muted-xs">选一个，文案和参数自动配好</span>
      </div>

      <div className="segmented" role="tablist">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            className={`segment ${tab === t.id ? "active" : ""}`}
            onClick={() => { setTab(t.id); setError(null); }}
          >
            {t.label}
          </button>
        ))}
      </div>
      <p className="hint-line">{TABS.find((t) => t.id === tab)?.hint}</p>

      {error && <div className="inline-error">{error}</div>}

      {tab === "template" && (
        <div>
          <div className="chip-row">
            {templates.map((t) => (
              <button
                key={t.template_id}
                type="button"
                className={`chip ${effectiveTemplate === t.template_id ? "active" : ""}`}
                onClick={() => setSelectedTemplate(t.template_id)}
              >
                {t.name}
              </button>
            ))}
          </div>
          {activeTemplate && (
            <div className="preset-preview">
              <p className="preset-title">{activeTemplate.name}</p>
              <p className="muted-xs">{activeTemplate.scenario} · 填 {activeTemplate.input_hint}</p>
              <p className="preset-script">{activeTemplate.script_starter}</p>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => onApply({
                  label: activeTemplate.name,
                  text: activeTemplate.script_starter,
                  styleId: activeTemplate.style_id,
                  templateId: activeTemplate.template_id,
                  modeId: activeTemplate.mode_id,
                })}
              >
                套用这个模板并填入文案
              </button>
              <p className="muted-xs" style={{ marginTop: 6 }}>
                骨架为通用话术，请把【】里的内容换成你自己的真实信息。
              </p>
            </div>
          )}
        </div>
      )}

      {tab === "skill" && (
        <div>
          <div className="chip-row">
            {skills.map((s) => (
              <button
                key={s.skill_id}
                type="button"
                className={`chip ${selectedSkill === s.skill_id ? "active" : ""}`}
                onClick={() => { setSelectedSkill(s.skill_id); setSkillPreview(null); }}
              >
                {s.name}
              </button>
            ))}
          </div>
          {activeSkill && (
            <div className="preset-preview">
              <p className="muted-xs">{activeSkill.input_hint}</p>
              <textarea
                className="compact"
                placeholder={activeSkill.input_hint}
                value={keywords}
                onChange={(e) => setKeywords(e.target.value)}
              />
              <button
                type="button"
                className="btn-secondary"
                disabled={loading || !keywords.trim()}
                onClick={handleExpandSkill}
              >
                {loading ? "扩写中..." : "AI 扩写成口播文案"}
              </button>
              {skillPreview && (
                <div style={{ marginTop: 10 }}>
                  <p className="muted-xs">
                    {skillPreview.expanded ? "已扩写，可直接填入：" : "【未启用 AI 扩写】原样返回，建议补充完整："}
                  </p>
                  <div className="preset-script">{skillPreview.script}</div>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => onApply({ label: activeSkill.name, text: skillPreview.script, styleId: activeSkill.recommended_style_id, modeId: activeSkill.recommended_mode_id })}
                  >
                    用这段文案继续
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {tab === "extract" && (
        <div>
          <textarea
            className="compact"
            placeholder="粘贴抖音 App 分享文本（含链接），例如：0.00 复制打开抖音... https://v.douyin.com/xxxx/"
            value={shareText}
            onChange={(e) => setShareText(e.target.value)}
          />
          <button
            type="button"
            className="btn-secondary"
            disabled={loading || !shareText.trim()}
            onClick={handleExtract}
          >
            {loading ? "提取中..." : "提取文案并拆解结构"}
          </button>
          {extractResult && (
            <div className="preset-preview">
              <p className="muted-xs">已提取（{extractResult.platform}）：</p>
              <p className="preset-script">{extractResult.caption}</p>
              {extractResult.structure && (
                <div className="structure-box">
                  <div>开场：{extractResult.structure.hook || "（未识别）"}</div>
                  {extractResult.structure.points.length > 0 && <div>要点：{extractResult.structure.points.join(" / ")}</div>}
                  {extractResult.structure.cta && <div>号召：{extractResult.structure.cta}</div>}
                  <div className="warn-text">{extractResult.structure.originality_notice}</div>
                </div>
              )}
              <button
                type="button"
                className="btn-secondary"
                onClick={() => onApply({ label: "爆款结构参考", text: extractResult.caption })}
              >
                填入文案框，改写为原创
              </button>
            </div>
          )}
        </div>
      )}

      {tab === "manual" && (
        <p className="muted-xs" style={{ margin: 0 }}>
          直接在下方「02 编辑文案」输入即可；需要一次生成多条时，点文案框下方的「批量模式」。
        </p>
      )}
    </section>
  );
}
