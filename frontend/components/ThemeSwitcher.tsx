"use client";

import { useEffect, useState } from "react";

/**
 * 用户端背景色主题切换。
 *
 * - 4 套深色预设（墨黑 / 石墨 / 午夜蓝 / 深林绿）+ 1 套浅色「羊皮色」，只改 CSS 变量；
 *   浅色主题把品牌琥珀压深一档、正文换深墨色，保证对比度（不是简单反色）；
 * - 选择存在 localStorage（键 video-theme），刷新后保持；换设备不影响别人的设置；
 * - 首屏用内联脚本（见 app/layout.tsx 的 ThemeBootScript）在 hydration 前把 data-theme 写上去，
 *   避免"先闪一下默认色再切换"。
 *
 * 浅色主题的适配方式：把原先硬编码的颜色（输入框 #0e141b、危险色 #ff7b72、
 * 遮罩/阴影 rgba(0,0,0,.x) 等）统一收进 CSS 变量（--input-bg / --danger / --backdrop ...），
 * 由主题整体覆盖，因此组件里不再出现写死的深色。
 */
export const THEMES = [
  { id: "ink", label: "墨黑", swatch: "#0b0f14" },
  { id: "graphite", label: "石墨", swatch: "#16181d" },
  { id: "midnight", label: "午夜蓝", swatch: "#0a1020" },
  { id: "forest", label: "深林绿", swatch: "#0b1512" },
  { id: "parchment", label: "羊皮色", swatch: "#f4e9d3" },
] as const;

export type ThemeId = (typeof THEMES)[number]["id"];

const STORAGE_KEY = "video-theme";

export function applyTheme(theme: string) {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.theme = theme;
}

export default function ThemeSwitcher() {
  const [theme, setTheme] = useState<ThemeId>("ink");
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const saved = (typeof window !== "undefined" && window.localStorage.getItem(STORAGE_KEY)) || "ink";
    const valid = THEMES.some((t) => t.id === saved) ? (saved as ThemeId) : "ink";
    setTheme(valid);
    applyTheme(valid);
  }, []);

  function choose(next: ThemeId) {
    setTheme(next);
    applyTheme(next);
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      /* 隐私模式下 localStorage 可能不可用，仅本次生效 */
    }
    setOpen(false);
  }

  return (
    <div className="theme-switcher">
      <button
        type="button"
        className="theme-trigger"
        aria-label="切换背景色"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="theme-dot" data-theme-dot={theme} />
        背景色
      </button>
      {open && (
        <div className="theme-menu" role="menu">
          {THEMES.map((item) => (
            <button
              key={item.id}
              type="button"
              role="menuitemradio"
              aria-checked={theme === item.id}
              className={theme === item.id ? "on" : ""}
              onClick={() => choose(item.id)}
            >
              <span className="theme-dot" style={{ background: item.swatch }} />
              {item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
