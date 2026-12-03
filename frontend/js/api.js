// Minimal client of the backend REST API: bearer token, transparent refresh, uniform errors.
// Tokens live in sessionStorage (closed with the tab, not shared between tabs).

const BASE = (window.APP_CONFIG && window.APP_CONFIG.apiBase) || "";
const STORE = "darwin.session";

export class ApiError extends Error {
  constructor(status, detail, requestId) {
    super(formatDetail(status, detail));
    this.status = status;
    this.requestId = requestId;
  }
}

function formatDetail(status, detail) {
  if (Array.isArray(detail)) return detail.map((e) => e.msg).join("; ");
  if (typeof detail === "string") return detail;
  return `Errore HTTP ${status}`;
}

export const session = {
  get() {
    try { return JSON.parse(sessionStorage.getItem(STORE)); } catch { return null; }
  },
  set(tokens) {
    sessionStorage.setItem(STORE, JSON.stringify({
      access: tokens.access_token,
      refresh: tokens.refresh_token,
      mustChange: tokens.must_change_password,
    }));
  },
  clear() { sessionStorage.removeItem(STORE); },
};

let refreshing = null;

async function refreshTokens() {
  const s = session.get();
  if (!s || !s.refresh) throw new ApiError(401, "Sessione scaduta");
  if (!refreshing) {
    refreshing = raw("POST", "/api/v1/auth/refresh", { refresh_token: s.refresh }, null)
      .then((tokens) => { session.set(tokens); return tokens; })
      .catch((err) => { session.clear(); throw err; })
      .finally(() => { refreshing = null; });
  }
  return refreshing;
}

async function raw(method, path, body, token, { blob = false } = {}) {
  const headers = {};
  if (body !== undefined && body !== null) headers["Content-Type"] = "application/json";
  if (token) headers["Authorization"] = `Bearer ${token}`;
  let res;
  try {
    res = await fetch(BASE + path, {
      method, headers, body: body != null ? JSON.stringify(body) : undefined,
      credentials: "omit", cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "Servizio non raggiungibile");
  }
  const requestId = res.headers.get("x-request-id");
  if (!res.ok) {
    let detail = null;
    try { detail = (await res.json()).detail; } catch { /* not JSON */ }
    if (res.status === 429) {
      const retry = res.headers.get("retry-after");
      detail = `Troppi tentativi${retry ? `, riprova tra ${retry} s` : ""}`;
    }
    throw new ApiError(res.status, detail, requestId);
  }
  if (res.status === 204) return null;
  if (blob) return { blob: await res.blob(), headers: res.headers };
  return res.json();
}

// Authenticated request: on 401 tries one refresh, then repeats the request once.
export async function api(method, path, body, opts) {
  const s = session.get();
  try {
    return await raw(method, path, body, s && s.access, opts);
  } catch (err) {
    if (err.status !== 401 || !s || !s.refresh || path.startsWith("/api/v1/auth/")) throw err;
    const tokens = await refreshTokens();
    return raw(method, path, body, tokens.access_token, opts);
  }
}

export const auth = {
  async login(username, password) {
    const tokens = await raw("POST", "/api/v1/auth/login", { username, password }, null);
    session.set(tokens);
    return tokens;
  },
  async logout() {
    const s = session.get();
    if (s) {
      try { await raw("POST", "/api/v1/auth/logout", { refresh_token: s.refresh }, s.access); } catch { /* ignore */ }
    }
    session.clear();
  },
  me: () => api("GET", "/api/v1/auth/me"),
  async changePassword(current_password, new_password) {
    const tokens = await api("POST", "/api/v1/auth/change-password", { current_password, new_password });
    session.set(tokens);
    return tokens;
  },
};

export const ops = {
  ready: () => raw("GET", "/readyz", null, null).catch((e) => ({ status: e.status === 503 ? "not ready" : "down" })),
  version: () => raw("GET", "/version", null, null),
};
