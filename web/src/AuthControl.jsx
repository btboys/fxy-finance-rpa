import React, { useEffect, useRef, useState } from "react";
import { Checkbox, Input, Modal } from "antd";
import { BRAND } from "./brand.js";

/**
 * 顶栏的纷析云登录入口：
 * - 未登录：显示「未登录」，点击弹登录框；
 * - 已登录：显示账号名，鼠标浮动出信息面板（服务器 / 更换账号 / 解除授权）。
 */
export default function AuthControl({
  fxy,
  form,
  setForm,
  onAuthorize,
  onDeauthorize,
  loading,
  open,
  onOpenChange,
  disabled = false,
}) {
  const [peek, setPeek] = useState(false);
  const hideTimer = useRef(null);

  useEffect(() => () => clearTimeout(hideTimer.current), []);

  // 导入过程中不允许换账号/解除授权，浮层一并收起
  useEffect(() => {
    if (disabled) setPeek(false);
  }, [disabled]);

  const show = () => {
    clearTimeout(hideTimer.current);
    setPeek(true);
  };
  const hide = () => {
    hideTimer.current = setTimeout(() => setPeek(false), 120);
  };

  const openLogin = () => {
    setPeek(false);
    setForm((s) => ({ ...s, mobile: fxy ? fxy.user : s.mobile, password: "" }));
    onOpenChange(true);
  };

  const submit = async () => {
    const ok = await onAuthorize();
    if (ok) onOpenChange(false);
  };

  const revoke = () => {
    setPeek(false);
    onDeauthorize();
  };

  const hover = fxy && !disabled ? { onMouseEnter: show, onMouseLeave: hide } : {};

  return (
    <div className="auth-wrap" {...hover}>
      <button
        type="button"
        className={`topbar__auth${fxy ? " topbar__auth--on" : ""}`}
        onClick={() => (fxy ? setPeek((v) => !v) : openLogin())}
        disabled={disabled}
        title={disabled ? "导入过程中不可切换账号" : undefined}
        aria-haspopup="dialog"
        aria-expanded={Boolean(fxy && peek)}
      >
        <span className={`auth-dot${fxy ? " auth-dot--on" : ""}`} aria-hidden="true" />
        {BRAND} · {fxy ? fxy.user : "未登录"}
      </button>

      {fxy && peek && !disabled ? (
        <div className="auth-pop" role="dialog" aria-label={`${BRAND}账号信息`}>
          <div className="auth-pop__row">
            <span>账号</span>
            <b>{fxy.user}</b>
          </div>
          <div className="auth-pop__row">
            <span>服务器</span>
            <b className="auth-pop__url" title={fxy.baseUrl}>{fxy.baseUrl}</b>
          </div>
          <div className="auth-pop__actions">
            <button type="button" className="btn btn--ghost" onClick={openLogin}>更换账号</button>
            <button type="button" className="btn btn--link btn--muted" onClick={revoke}>解除授权</button>
          </div>
        </div>
      ) : null}

      <Modal
        open={open}
        title={`登录${BRAND}账号`}
        width={420}
        centered
        footer={null}
        onCancel={() => onOpenChange(false)}
      >
        <div className="auth-form">
          <div className="field">
            <label className="field__label" htmlFor="auth-base">服务器地址</label>
            <Input
              id="auth-base"
              value={form.baseUrl}
              placeholder="https://f3.fenxi365.com"
              onChange={(e) => setForm((s) => ({ ...s, baseUrl: e.target.value }))}
            />
          </div>
          <div className="auth-form__row">
            <div className="field">
              <label className="field__label" htmlFor="auth-mobile">账号</label>
              <Input
                id="auth-mobile"
                value={form.mobile}
                placeholder="手机号"
                onChange={(e) => setForm((s) => ({ ...s, mobile: e.target.value }))}
              />
            </div>
            <div className="field">
              <label className="field__label" htmlFor="auth-password">密码</label>
              <Input.Password
                id="auth-password"
                value={form.password}
                placeholder="密码"
                onChange={(e) => setForm((s) => ({ ...s, password: e.target.value }))}
                onKeyDown={(e) => e.key === "Enter" && submit()}
              />
            </div>
          </div>
          <Checkbox
            checked={form.remember}
            onChange={(e) => setForm((s) => ({ ...s, remember: e.target.checked }))}
          >
            记住账号密码
          </Checkbox>
          <div className="auth-form__actions">
            <button type="button" className="btn btn--ghost" onClick={() => onOpenChange(false)}>
              取消
            </button>
            <button type="button" className="btn btn--primary" onClick={submit} disabled={loading}>
              {loading ? "授权中…" : "授权"}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
