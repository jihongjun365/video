"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";
import type { BootstrapData, QueueStatus, ScriptBatchResult, ScriptImportResult, TaskView } from "@/lib/types";

const SLEEP = (ms: number) => new Promise((r) => setTimeout(r, ms));

function downloadCsv(filename: string, rows: string[][]) {
  const esc = (v: string) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const csv = "\ufeff" + rows.map((r) => r.map(esc).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function dedupe(texts: string[]): string[] {
  const seen = new Set<string>();
  return texts.filter((t) => {
    const key = t.replace(/\s+/g, "");
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

const STATUS_LABEL: Record<string, string> = {
  pending: "排队中",
  running: "生成中",
  done: "已完成",
  failed: "失败",
};

/**
 * 日产 100 条获客口播视频工厂：
 * 01 准备 100 篇文案（批量生成 / 导入） → 02 确认清单与成片设置 → 03 自动分批排产与进度
 */
export default function FactoryPanel({
  token,
  bootstrap,
  credits,
  tasks,
  onCreditsChanged,
  onTopUp,
  onTasksCreated,
}: {
  token: string;
  bootstrap: BootstrapData | null;
  credits: number;
  tasks: TaskView[];
  onCreditsChanged: (credits: number) => void;
  onTopUp: () => void;
  onTasksCreated: (ids: string[]) => void;
}) {
  const authHeaders = useMemo(() => ({ Authorization: `Bearer ${token}` }), [token]);
  const leadSkill = bootstrap?.skills.find((s) => s.skill_id === "lead_generation");

  const [source, setSource] = useState<"generate" | "import">("generate");
  const [business, setBusiness] = useState("");
  const [audience, setAudience] = useState("");
  const [pointsText, setPointsText] = useState("");
  const [cta, setCta] = useState("");
  const [count, setCount] = useState(100);
  const [engine, setEngine] = useState<"template" | "llm">("template");

  const [importRaw, setImportRaw] = useState("");
  const [scripts, setScripts] = useState<string[]>([]);
  const [sourceLabel, setSourceLabel] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [ruleIssues, setRuleIssues] = useState<string[]>([]);

  const [styleId, setStyleId] = useState("card_host");
  const [modeId, setModeId] = useState<string | undefined>(undefined);
  const [voice, setVoice] = useState<string | undefined>(undefined);
  const [speechRate, setSpeechRate] = useState(1.0);
  const [advancedOpen, setAdvancedOpen] = useState(false);

  const [queue, setQueue] = useState<QueueStatus | null>(null);
  const [submitted, setSubmitted] = useState<Record<string, string>>({});
  const [rejected, setRejected] = useState<{ text: string; reason: string }[]>([]);
  const [runState, setRunState] = useState<"idle" | "running" | "paused" | "done">("idle");
  const [runMessage, setRunMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const cancelRef = useRef(false);

  const loadQueue = useCallback(async () => {
    try {
      setQueue(await apiFetch<QueueStatus>("/api/queue/status"));
    } catch {
      // 状态刷新失败不打断排产
    }
  }, []);

  useEffect(() => { loadQueue(); }, [loadQueue]);
  useEffect(() => {
    if (runState !== "running") return;
    const t = setInterval(loadQueue, 5000);
    return () => clearInterval(t);
  }, [runState, loadQueue]);

  // 默认按「获客引流」技能自动匹配风格与模式，用户无需手工选择
  useEffect(() => {
    if (leadSkill && !sourceLabel) {
      setStyleId(leadSkill.recommended_style_id);
      setModeId(leadSkill.recommended_mode_id);
    }
  }, [leadSkill, sourceLabel]);

  const validScripts = useMemo(() => dedupe(scripts.map((s) => s.trim()).filter((s) => s.length <= 600)), [scripts]);
  const tooLong = scripts.filter((s) => s.trim().length > 600).length;
  const tasksById = useMemo(() => new Map(tasks.map((t) => [t.task_id, t])), [tasks]);
  const submittedTexts = useMemo(() => new Set([...Object.values(submitted), ...rejected.map((r) => r.text)]), [submitted, rejected]);
  const pendingCount = validScripts.filter((s) => !submittedTexts.has(s)).length;
  const submittedIds = Object.keys(submitted);
  const doneCount = submittedIds.filter((id) => tasksById.get(id)?.status === "done").length;
  const activeCount = submittedIds.filter((id) => ["pending", "running"].includes(tasksById.get(id)?.status || "")).length;
  const failedCount = submittedIds.filter((id) => tasksById.get(id)?.status === "failed").length + rejected.length;

  async function handleGenerateScripts() {
    setBusy(true);
    setError(null);
    try {
      const data = await apiFetch<ScriptBatchResult>("/api/scripts/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders },
        body: JSON.stringify({
          skill_id: "lead_generation",
          business,
          audience,
          selling_points: pointsText.split(/[,，、;\n]+/).map((s) => s.trim()).filter(Boolean),
          cta,
          count,
          engine,
          exclude: scripts,
        }),
      });
      setScripts((prev) => [...prev, ...data.scripts].slice(0, 100));
      setSourceLabel(data.ai_generated ? "AI 扩写" : "模板组合（非AI）");
      setNotice(data.notice);
      setRuleIssues(data.rule_issues ?? []);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleImport() {
    if (!importRaw.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const data = await apiFetch<ScriptImportResult>("/api/scripts/import", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders },
        body: JSON.stringify({ raw: importRaw }),
      });
      setScripts((prev) => [...prev, ...data.texts].slice(0, 100));
      setSourceLabel("手工导入");
      setNotice(`读到 ${data.total} 行，清洗去重后 ${data.unique} 条` +
        (data.skipped.length ? `；跳过 ${data.skipped.length} 项（空行/超长/重复）` : ""));
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleImportFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    setImportRaw(text);
    e.target.value = "";
  }

  function updateScript(idx: number, value: string) {
    setScripts((prev) => prev.map((s, i) => (i === idx ? value : s)));
  }

  function removeScript(idx: number) {
    setScripts((prev) => prev.filter((_, i) => i !== idx));
  }

  async function startRun() {
    const pending = validScripts.filter((s) => !submittedTexts.has(s));
    if (!pending.length) {
      setError("没有待排产的新文案；可编辑或导入更多文案");
      return;
    }
    if (credits < pending.length) {
      onTopUp();
      return;
    }
    cancelRef.current = false;
    setRunState("running");
    setError(null);
    let remaining = credits;
    const batchLimit = queue?.batch_texts_limit || 10;

    for (let i = 0; i < pending.length; i += batchLimit) {
      if (cancelRef.current) break;
      const batch = pending.slice(i, i + batchLimit);
      let accepted = false;
      for (let attempt = 0; attempt < 60 && !cancelRef.current; attempt++) {
        try {
          const res = await apiFetch<{ task_ids: string[]; credits_used: number; rejected: { index: number; reason: string }[] }>(
            "/api/generate/batch",
            {
              method: "POST",
              headers: { "Content-Type": "application/json", ...authHeaders },
              body: JSON.stringify({
                texts: batch,
                style_id: styleId,
                mode_id: modeId,
                voice,
                speech_rate: speechRate,
              }),
            }
          );
          remaining = Math.max(0, remaining - res.credits_used);
          onCreditsChanged(remaining);
          onTasksCreated(res.task_ids);
          setSubmitted((prev) => {
            const next = { ...prev };
            res.task_ids.forEach((id, idx) => { next[id] = batch[idx] ?? ""; });
            return next;
          });
          if (res.rejected.length) {
            setRejected((prev) => [
              ...prev,
              ...res.rejected.map((r) => ({ text: batch[r.index] ?? "", reason: r.reason })),
            ]);
          }
          setRunMessage(`已提交 ${i + batch.length} / ${pending.length} 条`);
          loadQueue();
          accepted = true;
          break;
        } catch (e: any) {
          if (e.status === 429) {
            setRunMessage("队列已满，自动等待 5 秒后继续提交…");
            await SLEEP(5000);
            continue;
          }
          setError(`排产已暂停：${e.message}`);
          setRunState("paused");
          return;
        }
      }
      if (!accepted) break;
    }
    setRunState(cancelRef.current ? "paused" : "done");
    setRunMessage(cancelRef.current ? "已暂停，点「继续排产」可接着提交剩余文案" : "全部文案已提交生产，可在下方查看成片");
  }

  const progress = validScripts.length ? Math.round(((submittedTexts.size) / validScripts.length) * 100) : 0;

  return (
    <div>
      <section className="card factory-hero">
        <div className="section-head">
          <div>
            <span className="step-badge">批量</span>
            <h2>日产 100 条获客口播视频</h2>
          </div>
          <span className="preset-tag">自动分批 · 逐条审核</span>
        </div>
        <p className="muted-xs" style={{ margin: 0 }}>
          一次准备 100 篇文案 → 自动按队列分批生成 100 条获客视频。文案阶段不消耗额度，生成视频按 1 条 = 1 次额度。
        </p>
      </section>

      <section className="card">
        <div className="section-head">
          <div>
            <span className="step-badge">01</span>
            <h2>准备文案</h2>
          </div>
          <span className="muted-xs">目标 100 篇</span>
        </div>
        <div className="segmented two-col">
          <button type="button" className={`segment ${source === "generate" ? "active" : ""}`}
            onClick={() => { setSource("generate"); setError(null); }}>
            批量生成 100 篇
          </button>
          <button type="button" className={`segment ${source === "import" ? "active" : ""}`}
            onClick={() => { setSource("import"); setError(null); }}>
            导入已有文案
          </button>
        </div>

        {source === "generate" ? (
          <div className="factory-form">
            <p className="field-label">你的业务 / 产品</p>
            <input type="text" value={business} onChange={(e) => setBusiness(e.target.value)}
              placeholder="例如：企业内训课程 / 本地家政保洁 / 财税咨询" />
            <p className="field-label">目标客户人群</p>
            <input type="text" value={audience} onChange={(e) => setAudience(e.target.value)}
              placeholder="例如：中小企业HR负责人 / 双职工家庭" />
            <p className="field-label">核心卖点（逗号或换行分隔，自动轮换）</p>
            <textarea className="compact" value={pointsText} onChange={(e) => setPointsText(e.target.value)}
              placeholder={"按岗位定制课纲\n课后有落地工具包\n真实案例复盘"} />
            <p className="field-label">结尾行动指引</p>
            <input type="text" value={cta} onChange={(e) => setCta(e.target.value)}
              placeholder="例如：评论区留言【想了解】或私信我" />
            <p className="field-label">生成数量：{count} 篇</p>
            <div className="chip-row">
              {[20, 50, 100].map((n) => (
                <button key={n} type="button" className={`chip ${count === n ? "active" : ""}`} onClick={() => setCount(n)}>
                  {n} 篇
                </button>
              ))}
              <input className="count-input" type="number" min={1} max={100} value={count}
                onChange={(e) => setCount(Math.max(1, Math.min(100, Number(e.target.value) || 1)))} />
            </div>
            <p className="field-label">文案引擎</p>
            <div className="chip-row">
              <button type="button" className={`chip ${engine === "template" ? "active" : ""}`} onClick={() => setEngine("template")}>
                模板组合（非AI · 秒出100篇）
              </button>
              <button type="button" className={`chip ${engine === "llm" ? "active" : ""}`} onClick={() => setEngine("llm")}>
                AI 扩写（需配置LLM · ≤10篇）
              </button>
            </div>
            <button type="button" className="btn-primary" style={{ marginTop: 14 }} disabled={busy} onClick={handleGenerateScripts}>
              {busy ? "生成中..." : `生成 ${count} 篇口播文案`}
            </button>
            <p className="muted-xs" style={{ marginTop: 8 }}>
              默认用获客话术骨架组合，<strong>不是 AI 生成</strong>；真实业务细节请自行核对，避免绝对化与功效承诺。
            </p>
          </div>
        ) : (
          <div>
            <textarea value={importRaw} onChange={(e) => setImportRaw(e.target.value)}
              placeholder="每行一条文案，或直接粘贴 CSV（含「文案」表头）。自动去掉 1. / 1、编号并去重，单条不超过600字。" />
            <div className="task-actions" style={{ marginTop: 10 }}>
              <button type="button" className="btn-primary small" disabled={busy || !importRaw.trim()} onClick={handleImport}>
                {busy ? "导入中..." : "清洗并导入"}
              </button>
              <label className="btn-secondary small" style={{ cursor: "pointer" }}>
                上传 TXT / CSV
                <input type="file" accept=".txt,.csv,text/plain,text/csv" style={{ display: "none" }} onChange={handleImportFile} />
              </label>
            </div>
          </div>
        )}
        {notice && <p className="hint-line">{notice}</p>}
        {ruleIssues.length > 0 && (
          <div className="rule-issues">
            <strong>对话规则提示（{ruleIssues.length} 条，请人工确认）</strong>
            <ul>
              {ruleIssues.slice(0, 8).map((issue, i) => (
                <li key={i}>{issue}</li>
              ))}
            </ul>
            {ruleIssues.length > 8 && <span className="muted-xs">… 其余 {ruleIssues.length - 8} 条略</span>}
          </div>
        )}
        {error && <div className="inline-error">{error}</div>}
      </section>

      <section className="card">
        <div className="section-head">
          <div>
            <span className="step-badge">02</span>
            <h2>确认文案与成片设置</h2>
          </div>
          <span className="preset-tag">{validScripts.length} / 100 篇</span>
        </div>
        <p className="muted-xs" style={{ marginTop: 0 }}>
          {sourceLabel ? `文案来源：${sourceLabel} · ` : ""}已按「获客引流」自动匹配
          <strong> {bootstrap?.styles.find((s) => s.style_id === styleId)?.name || styleId}</strong>
          {modeId ? ` + ${bootstrap?.modes.find((m) => m.mode_id === modeId)?.name || modeId}` : ""}，可随时改。
        </p>

        <div className="factory-stats">
          <div><strong>{validScripts.length}</strong><span>可用文案</span></div>
          <div><strong>{pendingCount}</strong><span>待排产</span></div>
          <div><strong>{credits}</strong><span>剩余额度</span></div>
        </div>

        {tooLong > 0 && <div className="inline-error">有 {tooLong} 条文案超过 600 字，排产时会被跳过，请拆短或删除。</div>}

        {validScripts.length > 0 && (
          <>
            <div className="factory-toolbar">
              <button type="button" className="link-btn" onClick={() => setScripts((p) => dedupe(p))}>去重</button>
              <button type="button" className="link-btn"
                onClick={() => downloadCsv("口播文案清单.csv", [["序号", "文案"], ...validScripts.map((s, i) => [String(i + 1), s])])}>
                导出文案 CSV
              </button>
              <button type="button" className="link-btn" onClick={() => { setScripts([]); setSourceLabel(null); }}>清空</button>
            </div>
            <div className="script-list">
              {scripts.map((s, idx) => (
                <div key={idx} className="script-row">
                  <span className="script-no">{String(idx + 1).padStart(2, "0")}</span>
                  <textarea className="compact" value={s} onChange={(e) => updateScript(idx, e.target.value)} />
                  <button type="button" className="link-btn danger" onClick={() => removeScript(idx)}>删除</button>
                </div>
              ))}
            </div>
          </>
        )}

        <p className="field-label">画面风格</p>
        <div className="chip-row">
          {(bootstrap?.styles || []).map((s) => (
            <button key={s.style_id} type="button" className={`chip ${styleId === s.style_id ? "active" : ""}`}
              onClick={() => setStyleId(s.style_id)}>
              {s.name}
            </button>
          ))}
        </div>

        <button type="button" className="accordion-head" onClick={() => setAdvancedOpen(!advancedOpen)}>
          <span>高级设置（模式 / 音色 / 语速）</span>
          <span>{advancedOpen ? "收起 ▲" : "展开 ▼"}</span>
        </button>
        {advancedOpen && (
          <div className="advanced">
            <p className="field-label">创作模式</p>
            <div className="chip-row">
              {(bootstrap?.modes || []).map((m) => (
                <button key={m.mode_id} type="button" className={`chip ${modeId === m.mode_id ? "active" : ""}`}
                  onClick={() => setModeId(m.mode_id)}>
                  {m.name}
                </button>
              ))}
            </div>
            <p className="field-label">配音音色</p>
            <select value={voice || ""} onChange={(e) => setVoice(e.target.value || undefined)}>
              <option value="">默认音色（晓晓）</option>
              {(bootstrap?.voices || []).map((v) => (
                <option key={v.voice_id} value={v.voice_id}>{v.name} · {v.language}</option>
              ))}
            </select>
            <p className="field-label">语速：{speechRate.toFixed(1)}×</p>
            <input type="range" min={0.5} max={2.0} step={0.1} value={speechRate}
              onChange={(e) => setSpeechRate(parseFloat(e.target.value))} />
          </div>
        )}

        {queue && (
          <p className="muted-xs">
            当前排队 {queue.active}/{queue.max_queued}，单机并发 {queue.max_concurrent}；将自动按每批 ≤{queue.batch_texts_limit} 条提交，队列满自动等待，不跳过审核。
          </p>
        )}
        <button type="button" className="btn-primary cta" disabled={busy || runState === "running" || pendingCount === 0}
          onClick={startRun}>
          {runState === "running" ? "排产中..." :
            credits < pendingCount ? `额度不足，需 ${pendingCount} 次，点此充值` :
            `开始排产 ${pendingCount} 条 · 消耗 ${pendingCount} 次额度`}
        </button>
      </section>

      <section className="card">
        <div className="section-head">
          <div>
            <span className="step-badge">03</span>
            <h2>排产进度与成片</h2>
          </div>
          {submittedIds.length > 0 &&
            <button type="button" className="link-btn"
              onClick={() => downloadCsv("成片清单.csv", [
                ["序号", "文案", "状态", "下载地址"],
                ...submittedIds.map((id, i) => [String(i + 1), submitted[id], tasksById.get(id)?.status || "pending",
                  tasksById.get(id)?.video_url ? `${window.location.origin}${tasksById.get(id)?.video_url}` : ""]),
              ])}>
              导出成片清单 CSV
            </button>}
        </div>

        {submittedIds.length === 0 && rejected.length === 0 ? (
          <p className="muted-xs" style={{ margin: 0 }}>准备文案后点「开始排产」，这里会显示 100 条视频的实时进度与下载地址。</p>
        ) : (
          <>
            <div className="factory-stats four">
              <div><strong>{doneCount}</strong><span>已完成</span></div>
              <div><strong>{activeCount}</strong><span>排队/生成中</span></div>
              <div><strong>{failedCount}</strong><span>失败/未通过</span></div>
              <div><strong>{progress}%</strong><span>提交进度</span></div>
            </div>
            <div className="progress-track"><div className="progress-fill" style={{ width: `${progress}%` }} /></div>
            {runMessage && <p className="hint-line">{runMessage}</p>}
            {runState === "running" && (
              <button type="button" className="btn-secondary small" onClick={() => { cancelRef.current = true; }}>
                暂停自动提交
              </button>
            )}
            {(runState === "paused" || (runState === "done" && pendingCount > 0)) && (
              <button type="button" className="btn-primary small" onClick={startRun}>继续排产剩余 {pendingCount} 条</button>
            )}
            {rejected.length > 0 && (
              <div className="inline-error">
                有 {rejected.length} 条未通过审核或格式校验（未扣额度）：
                {rejected.slice(0, 3).map((r, i) => <div key={i}>· {r.reason}：{r.text.slice(0, 40)}</div>)}
                <button type="button" className="link-btn" style={{ marginTop: 6 }}
                  onClick={() => setRejected([])}>清除并重试这些文案</button>
              </div>
            )}
            <div className="factory-result-list">
              {submittedIds.map((id, i) => {
                const t = tasksById.get(id);
                const st = t?.status || "pending";
                return (
                  <div key={id} className="factory-result-row">
                    <span className="script-no">{String(i + 1).padStart(2, "0")}</span>
                    <div className="factory-result-body">
                      <div className="task-head">
                        <span className={`status-chip ${st}`}>{STATUS_LABEL[st] || st}</span>
                        <span className="muted-xs">{submitted[id].slice(0, 42)}</span>
                      </div>
                      {st === "failed" && <div className="muted-xs warn-text">{t?.error || "生成失败"}</div>}
                      {st === "done" && t?.video_url && (
                        <div className="task-actions" style={{ marginTop: 6 }}>
                          <button type="button" className="btn-secondary small" onClick={() => setPreviewId(previewId === id ? null : id)}>
                            {previewId === id ? "收起预览" : "预览"}
                          </button>
                          <a className="btn-secondary small" href={t.video_url} download>下载 MP4</a>
                        </div>
                      )}
                      {previewId === id && t?.video_url && <video src={t.video_url} controls playsInline />}
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}
        <p className="muted-xs" style={{ marginBottom: 0 }}>
          单机渲染需按队列顺序执行，100 条不会瞬间完成；每条导出视频均带「AI生成」显式标识与元数据隐式标识，并经过内容与长度校验。
        </p>
      </section>
    </div>
  );
}
