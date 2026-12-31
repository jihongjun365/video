"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

export type TemplateInfo = {
  template_id: string;
  name: string;
  scenario: string;
  style_id: string;
  mode_id: string;
  tags: string[];
  script_starter: string;
  input_hint: string;
};

/** P1 行业模板：点一次即自动带出话术骨架、推荐风格与创作模式，减少用户决策。 */
export default function TemplatePanel({
  onApply,
}: {
  onApply: (tpl: TemplateInfo) => void;
}) {
  const [templates, setTemplates] = useState<TemplateInfo[]>([]);
  const [selected, setSelected] = useState<string | null>(null);

  useEffect(() => {
    apiFetch("/api/templates")
      .then((data) => setTemplates(data.templates || []))
      .catch(() => setTemplates([]));
  }, []);

  if (!templates.length) return null;

  const active = templates.find((t) => t.template_id === selected);

  return (
    <div className="status-box" style={{ marginBottom: 20 }}>
      <p style={{ margin: "0 0 10px", fontWeight: 600, color: "var(--text)" }}>
        第一步：选一个行业模板（自动配好话术骨架与风格）
      </p>
      <div className="template-scroll">
        {templates.map((t) => (
          <button
            key={t.template_id}
            type="button"
            className={`template-chip ${selected === t.template_id ? "selected" : ""}`}
            onClick={() => setSelected(t.template_id)}
          >
            {t.name}
          </button>
        ))}
      </div>
      {active && (
        <div style={{ marginTop: 10 }}>
          <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 8px" }}>
            {active.scenario} · {active.input_hint}
          </p>
          <button
            className="primary"
            style={{ padding: 10, fontSize: 14 }}
            onClick={() => onApply(active)}
          >
            用「{active.name}」填入文案框
          </button>
          <p style={{ fontSize: 12, color: "var(--muted)", margin: "8px 0 0" }}>
            话术骨架是人工编写的通用模板，请把【】里的内容替换成你自己的真实信息。
          </p>
        </div>
      )}
    </div>
  );
}
