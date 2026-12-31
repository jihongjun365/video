import "./globals.css";

export const metadata = {
  title: "一句话生成口播视频",
  description: "输入一句话，选一个风格，AI自动生成口播短视频 MVP",
};

/**
 * 首屏前的主题恢复脚本：在 React hydration 之前把 localStorage 里的背景色写到 <html data-theme>，
 * 避免"先闪默认墨黑再切换"的抖动。内容固定、不拼接任何用户输入，因此没有 XSS 风险。
 */
const themeBootScript = `(function(){try{var t=localStorage.getItem("video-theme");if(t&&/^(ink|graphite|midnight|forest|parchment)$/.test(t)){document.documentElement.dataset.theme=t;}}catch(e){}})();`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN" data-theme="ink">
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeBootScript }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
