// API istemcisi: oturum çerezi (same-origin), CSRF belirteci, 401 yönlendirmesi, zaman aşımı.
export class ApiError extends Error {
  constructor(status, code, message) { super(message); this.status = status; this.code = code; }
}

let csrf = null;
let unauthorizedHandler = () => { location.replace("/login"); };
export const onUnauthorized = (fn) => { unauthorizedHandler = fn; };

export async function loadSession() {
  const r = await fetch("/api/auth/session", { credentials: "same-origin", cache: "no-store" });
  const j = await r.json();
  csrf = j.data.csrf_token;
  return j.data;
}

export async function api(path, { method = "GET", body, signal, timeout = 12000 } = {}) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeout);
  if (signal) signal.addEventListener("abort", () => ctl.abort(), { once: true });
  const headers = { Accept: "application/json" };
  if (method !== "GET") {
    if (!csrf) await loadSession();
    headers["X-CSRF-Token"] = csrf;
    headers["Content-Type"] = "application/json";
  }
  let res;
  try {
    res = await fetch(path, { method, headers, credentials: "same-origin", cache: "no-store", signal: ctl.signal,
      body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    if (signal && signal.aborted) throw new ApiError(0, "aborted", "İstek iptal edildi");
    throw new ApiError(0, "network", ctl.signal.aborted ? "Sunucu zamanında yanıt vermedi" : "Sunucuya ulaşılamıyor");
  } finally {
    clearTimeout(timer);
  }
  let json = null;
  try { json = await res.json(); } catch (e) { /* JSON değil */ }
  if (res.status === 401) {
    unauthorizedHandler(json && json.error);
    throw new ApiError(401, "unauthorized", "Oturum gerekli");
  }
  if (!res.ok || !json || !json.ok) {
    const er = (json && json.error) || {};
    throw new ApiError(res.status, er.code || "error", er.message || "Beklenmeyen hata (" + res.status + ")");
  }
  return json.data;
}

export const setCsrf = (t) => { csrf = t; };
