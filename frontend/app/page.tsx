"use client";

import { useEffect, useState } from "react";
import AuthPanel from "@/components/AuthPanel";
import Workspace from "@/components/Workspace";
import { apiFetch } from "@/lib/api";

type Session = { token: string; email: string; credits: number };

export default function HomePage() {
  const [session, setSession] = useState<Session | null>(null);
  const [checked, setChecked] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    const saved = localStorage.getItem("access_token");
    if (!saved) {
      setChecked(true);
      return;
    }
    apiFetch<{ email: string; credits: number }>("/api/auth/me", {
      headers: { Authorization: `Bearer ${saved}` },
    })
      .then((user) => setSession({ token: saved, email: user.email, credits: user.credits }))
      .catch((e: any) => {
        if (e.status === 401) localStorage.removeItem("access_token");
        else setLoadError(`服务连接异常：${e.message}`);
      })
      .finally(() => setChecked(true));
  }, []);

  function handleAuthed(token: string, email: string, credits: number) {
    localStorage.setItem("access_token", token);
    setSession({ token, email, credits });
    setLoadError(null);
  }

  function handleLogout() {
    localStorage.removeItem("access_token");
    setSession(null);
  }

  if (!checked) {
    return <main className="page loading-screen">正在连接工作台…</main>;
  }

  return (
    <main className="page">
      {loadError && <div className="inline-error">{loadError}</div>}
      {!session ? (
        <div className="auth-wrapper">
          <div className="brand hero-brand">
            <div className="brand-mark">AI</div>
            <div>
              <h1>一句话成片</h1>
              <p>选模板 → 改文案 → 一键生成口播视频</p>
            </div>
          </div>
          <AuthPanel onAuthed={handleAuthed} />
        </div>
      ) : (
        <Workspace
          token={session.token}
          initialEmail={session.email}
          initialCredits={session.credits}
          onLogout={handleLogout}
        />
      )}
    </main>
  );
}
