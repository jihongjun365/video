"use client";

export type StyleInfo = {
  style_id: string;
  name: string;
  description: string;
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
          <h3>{s.name}</h3>
          <p>{s.description}</p>
        </div>
      ))}
    </div>
  );
}
