"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import type { PackageInfo } from "@/lib/types";

/** 充值与兑换码面板：替换旧版 alert() 弹窗，错误就地展示 */
export default function TopUpSheet({
  token,
  packages,
  onCreditsUpdated,
  onClose,
}: {
  token: string;
  packages: PackageInfo[];
  onCreditsUpdated: (credits: number) => void;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [isError, setIsError] = useState(false);
  const [redeemHint, setRedeemHint] = useState<string>("");

  // 兑换规则由运营在管理端配置（每人最多兑换几个码等），这里只展示提示
  useEffect(() => {
    let alive = true;
    apiFetch<{ hint: string }>("/api/redeem/rules")
      .then((d) => alive && setRedeemHint(d.hint || ""))
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  async function handleBuy(packageId: string) {
    setBusy(packageId);
    setMessage(null);
    try {
      const order = await apiFetch<{ order_id: string; pay_url?: string | null }>("/api/orders", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ package_id: packageId }),
      });
      if (order.pay_url) {
        // 已配置支付宝真实收款，跳转支付页；回调到账后重新刷新页面即可看到额度
        window.location.href = order.pay_url;
        return;
      }
      const pay = await apiFetch<{ credits: number }>(`/api/orders/${order.order_id}/mock_pay`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      });
      onCreditsUpdated(pay.credits);
      setIsError(false);
      setMessage("充值成功，额度已到账");
    } catch (e: any) {
      setIsError(true);
      setMessage(e.message);
    } finally {
      setBusy(null);
    }
  }

  async function handleRedeem() {
    if (!code.trim()) return;
    setBusy("redeem");
    setMessage(null);
    try {
      const data = await apiFetch<{ credits_added: number; total_credits: number }>("/api/redeem", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ code: code.trim() }),
      });
      onCreditsUpdated(data.total_credits);
      setCode("");
      setIsError(false);
      setMessage(`兑换成功，获得 ${data.credits_added} 次额度`);
    } catch (e: any) {
      setIsError(true);
      setMessage(e.message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-sheet" onClick={(e) => e.stopPropagation()}>
        <div className="section-head">
          <h2>额度充值</h2>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="redeem-row">
          <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="输入兑换码" />
          <button type="button" className="btn-secondary small" disabled={busy !== null || !code.trim()} onClick={handleRedeem}>兑换</button>
        </div>
        {redeemHint && <p className="redeem-hint">{redeemHint}</p>}
        {message && <div className={isError ? "inline-error" : "inline-success"}>{message}</div>}
        <p className="muted-xs">开发/测试环境为模拟支付；正式上线需接入支付宝真实收款（见 DEPLOYMENT.md）。</p>
        <div className="package-list">
          {packages.map((p) => (
            <div key={p.package_id} className="package-item">
              <div>
                <div className="package-name">{p.name}</div>
                <div className="muted-xs">{p.credits} 次生成</div>
              </div>
              <button type="button" className="btn-primary small" disabled={busy !== null} onClick={() => handleBuy(p.package_id)}>
                {busy === p.package_id ? "处理中" : `¥${(p.amount_cents / 100).toFixed(2)}`}
              </button>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
