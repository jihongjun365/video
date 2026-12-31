/**
 * 统一的 API 响应解析 —— 避免后端 500/502 返回纯文本 "Internal Server Error"
 * 时 res.json() 抛出 `Unexpected token 'I', "Internal S"... is not valid JSON`
 * 这类对用户毫无意义的错误。
 */
export type ApiError = Error & { status?: number; raw?: string };

export async function parseApiResponse<T = any>(res: Response): Promise<T> {
  const raw = await res.text();
  let data: any = null;
  try {
    data = raw ? JSON.parse(raw) : null;
  } catch {
    const snippet = raw.slice(0, 160).replace(/\s+/g, " ").trim();
    const err: ApiError = new Error(
      `服务器返回了非 JSON 响应（HTTP ${res.status}）：${snippet || "空响应"}；` +
      "请检查后端容器是否在运行、NEXT_PUBLIC_API_BASE 是否指向 backend:8000，并查看 docker compose logs backend"
    );
    err.status = res.status;
    err.raw = raw;
    throw err;
  }

  if (!res.ok) {
    const detail = data && typeof data === "object" ? data.detail : data;
    const message = typeof detail === "string" ? detail : JSON.stringify(detail ?? "请求失败");
    const err: ApiError = new Error(message || `请求失败（HTTP ${res.status}）`);
    err.status = res.status;
    throw err;
  }
  return data as T;
}

/** fetch + parseApiResponse 的便捷封装 */
export async function apiFetch<T = any>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  return parseApiResponse<T>(res);
}
