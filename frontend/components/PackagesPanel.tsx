"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

type Package = { package_id: string; name: string; credits: number; amount_cents: number };

export default function PackagesPanel({
  token,
  onCreditsUpdated,
}: {
  token: string;
  onCreditsUpdated: (credits: number) => void;
}) {
  const [packages, setPackages] = useState<Package[]>([]);
  const [open, setOpen] = useState(false);
  const [paying, setPaying] = useState<string | null>(null);
  const [redeemCode, setRedeemCode] = useState("");
  const [redeemMsg, setRedeemMsg] = useState<string | null>(null);
  const [redeemHint, setRedeemHint] = useState("");

  useEffect(() => {
    apiFetch("/api/packages")
      .then((data) => setPackages(data.packages || []))
      .catch(() => setPackages([]));
    // 兑换规则（每人上限等）由运营在管理端配置，这里只做提示
    apiFetch<{ hint: string }>("/api/redeem/rules")
      .then((data) => setRedeemHint(data.hint || ""))
      .catch(() => {});
  }, []);

  async function handleBuy(packageId: string) {
    setPaying(packageId);
    try {
      const order = await apiFetch("/api/orders", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ package_id: packageId }),
      });

      // 【仅开发/测试环境】直接调用mock_pay模拟支付成功，正式上线需要替换成真实的
      // 支付宝/微信支付扫码流程，见 backend/app/payment.py 的说明
      const payData = await apiFetch(`/api/orders/${order.order_id}/mock_pay`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      });
      onCreditsUpdated(payData.credits);
    } catch (e: any) {
      alert(e.message);
    } finally {
      setPaying(null);
    }
  }

  async function handleRedeem() {
    if (!redeemCode.trim()) return;
    setRedeemMsg(null);
    try {
      const data = await apiFetch("/api/redeem", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ code: redeemCode.trim() }),
      });
      onCreditsUpdated(data.total_credits);
      setRedeemMsg(`兑换成功，获得 ${data.credits_added} 次额度`);
      setRedeemCode("");
    } catch (e: any) {
      setRedeemMsg(e.message);
    }
  }

  return (
    <div style={{ marginBottom: 12 }}>
      <a
        href="#"
        style={{ color: "var(--accent-2)", fontSize: 13 }}
        onClick={(e) => {
          e.preventDefault();
          setOpen(!open);
        }}
      >
        {open ? "收起充值" : "额度不够？去充值"}
      </a>

      {open && (
        <div className="status-box" style={{ marginTop: 8 }}>
          <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 10px" }}>
            有兑换码？
          </p>
          <div style={{ display: "flex", gap: 8, marginBottom: 14 }}>
            <input
              value={redeemCode}
              onChange={(e) => setRedeemCode(e.target.value)}
              placeholder="输入兑换码"
              style={{
                flex: 1, padding: 8, borderRadius: 8, border: "1px solid var(--line)",
                background: "var(--card)", color: "var(--text)", fontSize: 13,
              }}
            />
            <button className="primary" style={{ width: "auto", padding: "6px 14px", fontSize: 12 }} onClick={handleRedeem}>
              兑换
            </button>
          </div>
          {redeemHint && <p className="redeem-hint" style={{ marginTop: -6, marginBottom: 10 }}>{redeemHint}</p>}
          {redeemMsg && <p style={{ fontSize: 12, color: "var(--accent-2)", marginTop: -8, marginBottom: 10 }}>{redeemMsg}</p>}

          <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 10px" }}>
            【开发测试环境】当前为模拟支付，点击直接到账，不会真实扣款。正式环境需接入真实支付渠道。
          </p>
          {packages.map((p) => (
            <div
              key={p.package_id}
              style={{
                display: "flex", justifyContent: "space-between", alignItems: "center",
                padding: "10px 0", borderBottom: "1px solid var(--line)",
              }}
            >
              <span style={{ fontSize: 13 }}>
                {p.name} · {p.credits}次 · ¥{(p.amount_cents / 100).toFixed(2)}
              </span>
              <button
                className="primary"
                style={{ width: "auto", padding: "6px 14px", fontSize: 12 }}
                disabled={paying === p.package_id}
                onClick={() => handleBuy(p.package_id)}
              >
                {paying === p.package_id ? "处理中..." : "购买"}
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
