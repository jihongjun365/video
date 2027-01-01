"use client";

export type StyleInfo = {
  style_id: string;
  name: string;
  description: string;
  /** 单价由运营在管理端「积分规则」配置，未配置时后端返回默认价 */
  credits?: number;
};

export default function StyleSelector({
  styles,
  selected,
  onSelect,
}: {
  styles: StyleInfo[];
  selected: string;
  onSelect: (styleId: string) => void;
}) {
  if (!styles.length) {
    return <p className="subtitle">风格列表加载中...</p>;
  }

  return (
    <div className="style-grid">
      {styles.map((s) => (
        <div
          key={s.style_id}
          className={`style-card ${selected === s.style_id ? "selected" : ""}`}
          onClick={() => onSelect(s.style_id)}
        >
          {/* 缩略图是用项目自己的渲染引擎预先生成的真实画面截帧，不是随便找的占位图，
              生成脚本见 backend/scripts/generate_style_previews.py */}
          <img
            src={`/style_previews/${s.style_id}.png`}
            alt={s.name}
            style={{ width: "100%", borderRadius: 10, marginBottom: 8, display: "block" }}
            onError={(e) => {
              (e.target as HTMLImageElement).style.display = "none";
            }}
          />
          <h3>
            {s.name}
            {typeof s.credits === "number" && (
              <span className="price-tag">{s.credits} 积分/条</span>
            )}
          </h3>
          <p>{s.description}</p>
        </div>
      ))}
    </div>
  );
}
