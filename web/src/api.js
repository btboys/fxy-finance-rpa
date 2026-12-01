// 本地客户端 HTTP API（Python 服务提供，凭据不下发浏览器）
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
  // 来源平台（注册表驱动）
  platforms: () => req("/api/platforms"),
  platformMe: (id) => req(`/api/platforms/${id}/me`),
  platformLogin: (id, d) => post(`/api/platforms/${id}/login`, d),
  platformLogout: (id) => post(`/api/platforms/${id}/logout`, {}),
  accounts: (id) => req(`/api/platforms/${id}/accounts`),
  // 纷析云授权（目标系统）
  fxyMe: () => req("/api/fxy/me"),
  fxyLogin: (d) => post("/api/fxy/login", d),
  fxyLogout: () => post("/api/fxy/logout", {}),
  // 导入编排（平台无关）
  importOne: (d) => post("/api/import", d),
};