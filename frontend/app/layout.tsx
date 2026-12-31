import "./globals.css";

export const metadata = {
  title: "一句话生成口播视频",
  description: "输入一句话，选一个风格，AI自动生成口播短视频 MVP",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
