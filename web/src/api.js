// 本地客户端 HTTP API（Python 服务提供，凭据不下发浏览器）
async function req(path, options = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...options });
  let body = null;
  try { body = await res.json(); } catch { /* 非 JSON */ }
  if (!res.ok) {
    const err = new Error((body && body.error) || `HTTP ${res.status}`);
    err.status = res.status;
    err.code = body && body.code;
    err.relogin = body && body.relogin;  // 需重新登录的来源平台 id
    throw err;
  }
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
  platformCaptcha: (id) => req(`/api/platforms/${id}/captcha`),
  platformLogin: (id, d) => post(`/api/platforms/${id}/login`, d),
  platformLogout: (id) => post(`/api/platforms/${id}/logout`, {}),
  accounts: (id) => req(`/api/platforms/${id}/accounts`),
  corps: (id) => req(`/api/platforms/${id}/corps`),
  switchCorp: (id, userId) => post(`/api/platforms/${id}/corp`, { userId }),
  // 纷析云授权（目标系统）
  fxyMe: () => req("/api/fxy/me"),
  fxyLogin: (d) => post("/api/fxy/login", d),
  fxyLogout: () => post("/api/fxy/logout", {}),
  // 导入编排（平台无关）
  importOne: (d) => post("/api/import", d),
  // 导入失败记录（本地服务端落盘，可二次查阅）
  // 扫码登录（微信小程序码，免密码、不受密码登录次数限制）
  platformQr: (id) => post(`/api/platforms/${id}/qr`, {}),
  platformQrPoll: (id, key) => post(`/api/platforms/${id}/qr-poll`, { key }),
  failures: (id) => req(`/api/failures/${id}`),
  clearFailures: (id, kind) => post(`/api/failures/${id}/clear`, kind ? { kind } : {}),
  // 版本与更新（更新包下载/安装由本地服务端执行，浏览器不接触分发地址）
  version: () => req("/api/version"),
  // force=true 绕过服务端 6 小时缓存；启动检查用 false，避免每次启动都请求 GitHub
  checkVersion: (force) => post("/api/version/check", force ? { force: true } : {}),
  startUpdate: () => post("/api/update/download", {}),
  updateStatus: () => req("/api/update/status"),
  applyUpdate: () => post("/api/update/apply", {}),
  saveUpdatePrefs: (d) => post("/api/update/prefs", d),
};
