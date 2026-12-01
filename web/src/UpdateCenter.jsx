import React, { useCallback, useEffect, useRef, useState } from "react";
import { Modal, message } from "antd";
import { api } from "./api.js";
import { renderNotes } from "./markdown.js";

// 偏好与检查缓存都在本地服务端（桌面端每次启动端口随机，
// localStorage 按 origin 隔离，重启即丢，不能用来存开关）。
function fmtBytes(n) {
  const size = Number(n) || 0;
  if (size <= 0) return "0 B";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function fmtTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const pad = (v) => String(v).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/**
 * 顶栏版本入口 + 更新面板。
 *
 * 数据流：GET /api/version 读取缓存（不出网）→ 命中节流阈值时 POST /api/version/check
 * 检查最新发行 → 有新版且允许安装时后台下载（POST /api/update/download，轮询
 * GET /api/update/status）→ 用户确认后 POST /api/update/apply 重启安装。
 */
export default function UpdateCenter() {
  const [info, setInfo] = useState(null);
  const [open, setOpen] = useState(false);
  const [checking, setChecking] = useState(false);
  const [auto, setAuto] = useState(true);
  const [phase, setPhase] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const autoStarted = useRef(null);   // 已自动下载过的版本，避免重复触发
  const prompted = useRef(null);      // 已提示过「下载完成」的版本

  const check = useCallback(async (manual) => {
    setChecking(true);
    if (manual) setError(null);
    try {
      const data = await api.checkVersion(manual);
      setInfo(data);
      setAuto(data.autoUpdate !== false);
      if (manual) {
        if (data.error) message.warning(data.error);
        else if (data.hasUpdate) message.success(`发现新版本 v${data.latest.version}`);
        else message.success("已是最新版本");
      }
    } catch (e) {
      if (manual) setError(e.message);
    } finally {
      setChecking(false);
    }
  }, []);

  const startDownload = useCallback(async (silent) => {
    setBusy(true);
    if (!silent) setError(null);
    try {
      setPhase(await api.startUpdate());
    } catch (e) {
      if (!silent) setError(e.message);
    } finally {
      setBusy(false);
    }
  }, []);

  // 首屏：读本地缓存立即显示版本；服务端缓存过期才真正出网检查
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const data = await api.version();
        if (!alive) return;
        setInfo(data);
        setAuto(data.autoUpdate !== false);
        if (data.checkEnabled && data.autoUpdate !== false) check(false);
      } catch {
        /* 本地服务异常时不打扰用户，顶栏只显示版本 */
      }
    })();
    return () => {
      alive = false;
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // 下载 / 安装进度轮询
  useEffect(() => {
    if (!phase || (phase.stage !== "downloading" && phase.stage !== "applying")) return undefined;
    const timer = setTimeout(async () => {
      try {
        setPhase(await api.updateStatus());
      } catch {
        /* 轮询失败下一轮重试 */
      }
    }, 600);
    return () => clearTimeout(timer);
  }, [phase]);

  // 自动更新：发现新版本且可安装时后台下载（只自动下载，安装仍需用户点一次）
  useEffect(() => {
    if (!auto || !info || !info.hasUpdate || !info.canInstall) return;
    if (!info.latest || !info.latest.asset) return;
    if (phase && ["downloading", "downloaded", "applying"].includes(phase.stage)) return;
    if (autoStarted.current === info.latest.version) return;
    autoStarted.current = info.latest.version;
    startDownload(true);
  }, [auto, info, phase, startDownload]);

  // 下载完成后自动打开面板，提示重启安装
  useEffect(() => {
    if (!auto || !phase || phase.stage !== "downloaded") return;
    if (prompted.current === phase.assetName) return;
    prompted.current = phase.assetName;
    setOpen(true);
  }, [auto, phase]);

  const toggleAuto = async (on) => {
    setAuto(on);
    try {
      await api.saveUpdatePrefs({ autoUpdate: on });
    } catch (e) {
      setAuto(!on);
      message.error(e.message);
    }
  };

  const applyNow = () => {
    Modal.confirm({
      title: "重启并安装新版本",
      content: "应用会立即关闭，安装完成后自动重新打开（若未自动打开请手动启动）。请先确认没有正在进行的导入。",
      okText: "立即更新",
      cancelText: "稍后",
      onOk: async () => {
        try {
          await api.applyUpdate();
          setPhase({ stage: "applying" });
          message.success("正在重启安装，稍候应用会自动打开");
        } catch (e) {
          setError(e.message);
        }
      },
    });
  };

  const current = info ? info.current : "";
  const latest = info && info.latest;
  const hasNew = Boolean(info && info.hasUpdate);
  const assetUrl = (latest && latest.asset && latest.asset.urls && latest.asset.urls[0]) || null;
  const downloadable = Boolean(hasNew && info.canInstall && latest && latest.asset);
  const stage = phase ? phase.stage : "idle";
  const percent = phase ? Number(phase.percent) || 0 : 0;

  const primary = (() => {
    if (!info) return null;
    if (stage === "applying") {
      return <button type="button" className="btn btn--primary" disabled>正在重启安装…</button>;
    }
    if (stage === "downloading") {
      return <button type="button" className="btn btn--primary" disabled>下载中 {percent}%</button>;
    }
    if (stage === "downloaded") {
      return <button type="button" className="btn btn--primary" onClick={applyNow}>重启并安装</button>;
    }
    if (downloadable) {
      return (
        <button type="button" className="btn btn--primary" onClick={() => startDownload(false)} disabled={busy}>
          {busy ? "准备中…" : hasNew ? `更新到 v${latest.version}` : "立即更新"}
        </button>
      );
    }
    return null;
  })();

  return (
    <>
      <button
        type="button"
        className={`ver-chip${hasNew ? " ver-chip--new" : ""}`}
        onClick={() => setOpen(true)}
        title={hasNew ? `有新版本 v${latest.version}` : "版本与更新"}
      >
        <span className="num">v{current || "—"}</span>
        {hasNew ? <span className="ver-chip__dot" aria-hidden="true" /> : null}
      </button>

      <Modal
        open={open}
        onCancel={() => setOpen(false)}
        footer={null}
        width={560}
        centered
        title="版本与更新"
        styles={{ body: { paddingTop: 4 } }}
      >
        <div className="ver">
          <div className="ver__head">
            <span className="ver__cur">
              当前 <b className="num">v{current || "—"}</b>
            </span>
            {latest ? <span className="ver__arrow" aria-hidden="true">→</span> : null}
            {latest ? (
              <span className={`ver__latest${hasNew ? " ver__latest--new" : ""}`}>
                最新 <b className="num">v{latest.version}</b>
              </span>
            ) : null}
            <span className="topbar__spacer" />
            <button
              type="button"
              className="btn btn--link"
              onClick={() => check(true)}
              disabled={checking || !info || !info.checkEnabled}
            >
              {checking ? "检查中…" : "检查更新"}
            </button>
          </div>

          {info && info.checkedAt ? (
            <div className="ver__meta">
              上次检查 {fmtTime(info.checkedAt)}
              {info.providerLabel ? <span className="ver__provider">更新源 {info.providerLabel}</span> : null}
            </div>
          ) : null}

          {error || (info && info.error) ? (
            <p className="ver__err">{error || info.error}</p>
          ) : null}

          {hasNew && latest ? (
            <>
              <div className="ver__section">
                更新内容
                {fmtDate(latest.publishedAt) ? <span className="ver__date">{fmtDate(latest.publishedAt)}</span> : null}
              </div>
              <div
                className="ver__notes"
                dangerouslySetInnerHTML={{ __html: renderNotes(latest.notes) || "<p>本次更新未附带说明。</p>" }}
              />
            </>
          ) : info && info.error ? (
            <p className="ver__empty">无法连接更新源，请检查网络后重试。</p>
          ) : (
            <p className="ver__empty">
              {info && info.checkEnabled ? "已是最新版本。" : "未开启在线更新检查。"}
            </p>
          )}

          {stage === "downloading" ? (
            <div className="ver__progress">
              <div className="ver__bar">
                <span style={{ width: `${Math.max(percent, 2)}%` }} />
              </div>
              <span className="ver__progress-text num">
                {percent}% · {fmtBytes(phase.downloaded)} / {fmtBytes(phase.total)}
                {phase.candidates > 1 ? ` · 线路 ${phase.attempt || 1}/${phase.candidates}` : ""}
              </span>
            </div>
          ) : null}

          {phase && phase.stage === "failed" ? (
            <p className="ver__err">下载失败：{phase.error}。可重试，或到下载页手动安装。</p>
          ) : null}

          {info && !info.desktop ? (
            <p className="ver__hint">当前为浏览器访问，自动更新需使用桌面客户端；也可到下载页手动更新。</p>
          ) : null}

          <div className="ver__actions">
            <label className="check">
              <input
                type="checkbox"
                checked={auto}
                onChange={(e) => toggleAuto(e.target.checked)}
              />
              自动更新（发现新版本自动下载）
            </label>
            <span className="topbar__spacer" />
            {assetUrl ? (
              <a className="btn btn--ghost" href={assetUrl} target="_blank" rel="noreferrer">
                手动下载
              </a>
            ) : null}
            {primary}
          </div>
        </div>
      </Modal>
    </>
  );
}
