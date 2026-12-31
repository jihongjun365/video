"use client";

import { useState } from "react";

export default function AuthPanel({
  onAuthed,
}: {
  onAuthed: (token: string, email: string, credits: number) => void;
}) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function handleSubmit() {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`/api/auth/${mode === "login" ? "login" : "register"}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "操作失败");
      localStorage.setItem("access_token", data.access_token);
      onAuthed(data.access_token, data.email, data.credits);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="status-box" style={{ marginBottom: 20 }}>
      <p style={{ margin: "0 0 10px", fontWeight: 600, color: "var(--text)" }}>
        {mode === "login" ? "登录" : "注册"}（注册即送 5 次免费生成额度）
      </p>
      <input
        type="email"
        placeholder="邮箱"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        style={{
          width: "100%", padding: 10, marginBottom: 8, borderRadius: 10,
          border: "1px solid #263140", background: "var(--card-bg)", color: "var(--text)",
        }}
      />
      <input
        type="password"
        placeholder="密码（至少6位）"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        style={{
          width: "100%", padding: 10, marginBottom: 8, borderRadius: 10,
          border: "1px solid #263140", background: "var(--card-bg)", color: "var(--text)",
        }}
      />
      {error && <p style={{ color: "#ff7b72", fontSize: 13 }}>{error}</p>}
      <button className="primary" disabled={loading || !email || !password} onClick={handleSubmit}>
        {loading ? "处理中..." : mode === "login" ? "登录" : "注册"}
      </button>
      <p style={{ fontSize: 13, color: "var(--muted)", marginTop: 8, textAlign: "center" }}>
        {mode === "login" ? "还没有账号？" : "已经有账号？"}
        <a
          href="#"
          style={{ color: "var(--accent-2)", marginLeft: 4 }}
          onClick={(e) => {
            e.preventDefault();
            setMode(mode === "login" ? "register" : "login");
            setError(null);
          }}
        >
          {mode === "login" ? "去注册" : "去登录"}
        </a>
      </p>
    </div>
  );
}
