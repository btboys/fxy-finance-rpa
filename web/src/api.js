// 本地客户端 HTTP API（Python webapp 提供，凭据不下发浏览器）
async function req(path, options = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...options });
  let body = null;
  try { body = await res.json(); } catch { /* 非 JSON */ }
  if (!res.ok) throw new Error((body && body.error) || `HTTP ${res.status}`);
  return body;
}

const post = (path, data) => req(path, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(data),
});

export const api = {
  jdyMe: () => req("/api/me"),
  fxyMe: () => req("/api/fxy/me"),
  fxyLogin: (d) => post("/api/fxy/login", d),
  fxyLogout: () => post("/api/fxy/logout", {}),
  jdyLogin: (d) => post("/api/fxy/jdy-login", d),
  accounts: () => req("/api/fxy/accounts"),
  importOne: (d) => post("/api/fxy/import", d),
};