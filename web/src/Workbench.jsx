import React, { useCallback, useEffect, useRef, useState } from "react";
import { Modal, message } from "antd";
import { api } from "./api.js";
import { BRAND } from "./brand.js";
import UpdateCenter from "./UpdateCenter.jsx";

/* ============================================================
   设计方向：理性工具（Stripe 派）
   - 唯一强调色用于主按钮 / 选中 / 进度 / 当前步骤
   - 顶部品牌区 56px + 排印式步骤条 52px
   - 单页工作台：平台切换内嵌在登录卡，不再有独立首页
   ============================================================ */

const STANDARDS = [
  ["SMALL_BUSINESS", "小企业会计准则"],
  ["BUSINESS", "企业会计准则"],
  ["BUSINESS20191", "企业会计准则(2019未执行新准则)"],
  ["BUSINESS20192", "企业会计准则(2019已执行新准则)"],
  ["NONGOVERNMENTAL", "民间非营利组织会计制度"],
  ["FARMER", "农民专业合作社财务会计制度"],
  ["TRADE_UNION", "工会会计制度"],
];

const VAT_TYPES = [
  ["SMALL_SCALE", "小规模纳税人"],
  ["COMMONLY", "一般纳税人"],
];

const STEP_LABELS = ["授权纷析云账号", "登录并加载账套", "比对并导入"];

/* 表格列宽（与 A 版设计稿一致，名称列已加宽以容纳 tag） */
const COLS = [44, "auto", 112, 232, 248, 104];

function fmtNum(n) {
  return Number(n || 0).toLocaleString("zh-CN");
}

/* ---------------- 小组件 ---------------- */

function IconSearch() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="7" cy="7" r="4.6" stroke="currentColor" strokeWidth="1.5" />
      <path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}

function IconCheck({ size = 10 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 12 12" fill="none" aria-hidden="true">
      <path d="M2 6.4l2.6 2.6L10 3.4" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function Tag({ tone = "gray", dot, children, title }) {
  return (
    <span className={`tag tag--${tone}`} title={title}>
      {dot ? <span className="tag__dot" /> : null}
      {children}
    </span>
  );
}

function Switch({ checked, onChange, disabled, label }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      className={`switch${checked ? " switch--on" : ""}`}
      onClick={() => !disabled && onChange(!checked)}
    >
      <span className="switch__knob" />
    </button>
  );
}

function StatusCell({ st, onFailDetail }) {
  if (!st) return <Tag tone="gray" dot>等待</Tag>;
  if (st.state === "run") return <Tag tone="blue" dot>导入中…</Tag>;
  if (st.state === "ok") return <Tag tone="green" dot>成功</Tag>;
  if (st.state === "fail") {
    return (
      <button
        type="button"
        className="tag tag--red tag--clickable"
        title={st.msg || "查看失败详情"}
        onClick={() => onFailDetail && onFailDetail()}
      >
        <span className="tag__dot" />
        失败
      </button>
    );
  }
  return <Tag tone="gray" dot>等待</Tag>;
}

function fmtTime(at) {
  if (!at) return "";
  try {
    return new Date(at).toLocaleString("zh-CN", { hour12: false });
  } catch {
    return "";
  }
}

/* ---------------- 主组件 ---------------- */

export default function Workbench({ platforms, platform, onPlatformChange }) {
  // 纷析云授权
  const [fxy, setFxy] = useState(null);
  const [fxyForm, setFxyForm] = useState({
    baseUrl: localStorage.getItem("fxy.base") || import.meta.env.VITE_FXY_BASE_URL || "",
    mobile: "",
    password: "",
    remember: true,
  });

  // 来源平台登录
  const [sess, setSess] = useState(null);
  const [platForm, setPlatForm] = useState({ account: "", password: "", remember: true });

  // 账套数据
  const [accounts, setAccounts] = useState([]);
  const [names, setNames] = useState({});
  const [rowStd, setRowStd] = useState({});
  const [stdAuto, setStdAuto] = useState({});
  const [status, setStatus] = useState({});
  const [selected, setSelected] = useState([]);

  // 筛选与参数
  const [keyword, setKeyword] = useState("");
  const [onlyPending, setOnlyPending] = useState(false);
  const [std, setStd] = useState("SMALL_BUSINESS");
  const [vat, setVat] = useState("SMALL_SCALE");

  // 扫码登录
  const [qr, setQr] = useState(null);          // {key, image}
  const [qrOpen, setQrOpen] = useState(false);
  const [qrLoading, setQrLoading] = useState(false);
  const [qrTries, setQrTries] = useState(0);
  const qrTriesRef = useRef(0);
  const qrTimer = useRef(null);
  useEffect(() => {
    qrTriesRef.current = qrTries;
  }, [qrTries]);

  // 加载与执行
  const [loading, setLoading] = useState({});
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState(null);

  // 导入问题记录（失败 / 告警）：本地服务端落盘（跨重启/跨端口保留），可随时二次查阅
  const [failures, setFailures] = useState([]);
  const [warnings, setWarnings] = useState([]);
  const [failOpen, setFailOpen] = useState(false);

  const refreshFailures = useCallback(() => {
    api
      .failures(platform.id)
      .then((d) => {
        setFailures(d.failures || []);
        setWarnings(d.warnings || []);
      })
      .catch(() => {});
  }, [platform.id]);

  const clearIssues = (kind) => {
    api
      .clearFailures(platform.id, kind)
      .then(() => (kind === "warning" ? setWarnings([]) : setFailures([])))
      .catch((e) => message.error(e.message));
  };

  const copyIssues = () => {
    const lines = [...failures.map((f) => ["导入失败", f]), ...warnings.map((f) => ["导入告警", f])]
      .map(([tag, f]) => `[${tag}] ${f.name || f.acctId}\t${fmtTime(f.at)}\t${f.msg}`);
    const text = lines.join("\n");
    if (navigator.clipboard && text) {
      navigator.clipboard.writeText(text).then(
        () => message.success("问题详情已复制"),
        () => message.error("复制失败，请手动选择文本")
      );
    }
  };

  // 多企业（精斗云等）：当前企业切换
  const supportsCorp = (platform.supports || []).includes("corp");
  const [corps, setCorps] = useState([]);
  const [corpPick, setCorpPick] = useState(null);   // 切换中的目标企业（回显用）
  const [acctNotice, setAcctNotice] = useState(null); // 当前企业无记账服务等提示

  const autoLoaded = useRef(false);
  const setLoad = (k, v) => setLoading((s) => ({ ...s, [k]: v }));
  const curCorp = corps.find((c) => c.current);
  const curCorpUserId = (curCorp || {}).userId;

  /* 首次进入：恢复已有授权/登录态，并自动加载账套 */
  useEffect(() => {
    api.fxyMe()
      .then((me) => {
        if (!me.authorized) return;
        setFxy({ user: me.user, baseUrl: me.baseUrl });
      })
      .catch(() => {});
  }, []);

  const loadAccounts = useCallback(
    async (silent) => {
      if (!sess) return;
      setLoad("acct", true);
      try {
        const d = await api.accounts(platform.id);
        const pack = d.accounts || {};
        const list = pack.items || [];
        setAcctNotice(pack.reason ? pack.message || "当前企业未开通记账服务" : null);
        if (pack.reason) {
          message.warning({ content: pack.message || "当前企业未开通记账服务", key: "no-cloud-service", duration: 6 });
        }
        setAccounts(list);
        setNames(Object.fromEntries(list.map((a) => [a.acctId, a.name || ""])));
        setRowStd(Object.fromEntries(list.map((a) => [a.acctId, a.standard || std])));
        setStdAuto(Object.fromEntries(list.map((a) => [a.acctId, true])));
        setStatus({});
        setProgress(null);
        setSelected(list.filter((a) => !a.imported).map((a) => a.acctId));
        const dup = list.filter((a) => a.imported).length;
        if (dup && !silent) message.info(`已比对${BRAND}账套：${dup} 个已导入，默认未勾选`);
      } catch (e) {
        message.error(e.message);
      } finally {
        setLoad("acct", false);
      }
    },
    [platform.id, sess, std]
  );

  /* 企业列表：登录/恢复后加载，供「当前企业」下拉切换 */
  const loadCorps = useCallback(async () => {
    if (!supportsCorp) return;
    try {
      const d = await api.corps(platform.id);
      setCorps(d.items || []);
    } catch (e) {
      setCorps([]);
    }
  }, [platform.id, supportsCorp]);

  useEffect(() => {
    if (!sess) {
      setCorps([]);
      return;
    }
    loadCorps();
  }, [sess, loadCorps]);

  const changeCorp = async (userId) => {
    if (!userId || String(userId) === String(curCorpUserId)) return;
    if (!corps.some((c) => String(c.userId) === String(userId))) return;
    setCorpPick(userId);
    setLoad("corp", true);
    try {
      const d = await api.switchCorp(platform.id, userId);
      const name = (d.corp && d.corp.corpName) || "新企业";
      setSess((s) => ({ ...(s || {}), corpName: name }));
      setAccounts([]);
      setSelected([]);
      setStatus({});
      setProgress(null);
      setKeyword("");
      setAcctNotice(null);
      message.success(`已切换到「${name}」`);
      await loadAccounts(true);
    } catch (e) {
      message.error(e.message);
    } finally {
      setLoad("corp", false);
      setCorpPick(null);
    }
  };

  /* 免登录恢复后自动加载（仅一次，且需平台会话已存在） */
  useEffect(() => {
    if (!sess || autoLoaded.current) return;
    autoLoaded.current = true;
    loadAccounts(true);
  }, [sess, loadAccounts]);

  /* 平台切换：清空账套与登录态 */
  useEffect(() => {
    setAccounts([]);
    setCorps([]);
    setAcctNotice(null);
    setCorpPick(null);
    setFailOpen(false);
    setFailures([]);
    setWarnings([]);
    setSelected([]);
    setStatus({});
    setProgress(null);
    setKeyword("");
    setPlatForm({ account: "", password: "", remember: true });
    autoLoaded.current = false;
    api.fxyMe()
      .then((me) => {
        const has = (me.platforms || []).includes(platform.id);
        if (!has) {
          setSess(null);
          return;
        }
        // 取真实企业名，避免展示占位文案
        api
          .platformMe(platform.id)
          .then((r) =>
            setSess({
              corpName: (r.corp && r.corp.corpName) || `${platform.name}已登录`,
              account: r.account || (r.corp && r.corp.loginAccount) || "",
            })
          )
          .catch(() => setSess({ corpName: `${platform.name}已登录` }));
      })
      .catch(() => setSess(null));
    refreshFailures();
  }, [platform.id, platform.name, refreshFailures]);

  /* ---------- 授权与登录 ---------- */

  const authorizeFx = async () => {
    const { baseUrl, mobile, password, remember } = fxyForm;
    if (!/^https?:\/\//.test(baseUrl.trim())) return message.error("服务器地址需以 http:// 或 https:// 开头");
    if (!mobile.trim() || !password) return message.error(`请输入${BRAND}账号和密码`);
    setLoad("fxy", true);
    try {
      const d = await api.fxyLogin({ baseUrl: baseUrl.trim(), mobile: mobile.trim(), password, remember });
      localStorage.setItem("fxy.base", d.baseUrl);
      setFxy({ user: d.user, baseUrl: d.baseUrl });
      message.success(`${BRAND}账号授权成功`);
    } catch (e) {
      message.error(e.message);
    } finally {
      setLoad("fxy", false);
    }
  };

  const deauthorizeFx = () => {
    api.fxyLogout().catch(() => {});
    setFxy(null);
    setFxyForm((s) => ({ ...s, password: "" }));
  };

  const loginPlatform = async () => {
    if (!fxy) return message.error(`请先授权${BRAND}账号`);
    if (!platForm.account.trim() || !platForm.password) return message.error(`请输入${platform.name}账号和密码`);
    setLoad("platform", true);
    try {
      const d = await api.platformLogin(platform.id, {
        account: platForm.account.trim(),
        password: platForm.password,
        remember: platForm.remember,
      });
      setSess({
        corpName: (d.corp && d.corp.corpName) || `${platform.name}已登录`,
        account: platForm.account.trim() || (d.corp && d.corp.loginAccount) || "",
      });
      setPlatForm((s) => ({ ...s, password: "" }));
      message.success(`${platform.name}登录成功`);
    } catch (e) {
      if (e.code === "LOGIN_LOCKED") {
        Modal.warning({
          title: `${platform.name}密码登录已被临时限制`,
          okText: "知道了",
          content: (
            <div>
              <p>{e.message}</p>
              <p style={{ color: "#697386", fontSize: 12, lineHeight: 1.7 }}>
                1. 直接在客户端点「微信扫码登录」（微信扫一扫确认即可，免密码、不消耗登录次数）；
                <br />
                2. 或打开精斗云网页，用「验证码登录」或「扫码登录」页签进入；
                <br />
                3. 客户端已有会话仍可继续导入；密码限制一般 24 小时内自动解除。
              </p>
            </div>
          ),
        });
      } else {
        message.error(e.message);
      }
    } finally {
      setLoad("platform", false);
    }
  };

  /* ---------- 扫码登录（微信小程序码） ---------- */

  const stopQrPoll = () => {
    if (qrTimer.current) {
      clearTimeout(qrTimer.current);
      qrTimer.current = null;
    }
  };

  const pollQr = (key) => {
    stopQrPoll();
    qrTimer.current = setTimeout(async () => {
      setQrTries((n) => n + 1);
      if (qrTriesRef.current >= 75) {
        stopQrPoll();
        message.warning("二维码已过期，请刷新后重试");
        setQr(null);
        return;
      }
      try {
        const d = await api.platformQrPoll(platform.id, key);
        if (d.state === "ok") {
          stopQrPoll();
          setQrOpen(false);
          setQr(null);
          setSess({ corpName: (d.corp && d.corp.corpName) || `${platform.name}已登录`, account: "" });
          refreshFailures();
          message.success(`${platform.name}扫码登录成功`);
          return;
        }
        pollQr(key);
      } catch (e) {
        stopQrPoll();
        message.error(e.message);
        setQr(null); // 失效后提示刷新
      }
    }, 2000);
  };

  const startQrLogin = async () => {
    setQrLoading(true);
    setQrOpen(true);
    setQr(null);
    setQrTries(0);
    qrTriesRef.current = 0;
    stopQrPoll();
    try {
      const d = await api.platformQr(platform.id);
      setQr({ key: d.key, image: d.image });
      pollQr(d.key);
    } catch (e) {
      message.error(e.message);
      setQrOpen(false);
    } finally {
      setQrLoading(false);
    }
  };

  const closeQrModal = () => {
    stopQrPoll();
    setQrOpen(false);
    setQr(null);
  };

  const switchAccount = () => setSess(null);

  /* ---------- 行内编辑 ---------- */

  const changeRule = (id, v) => {
    setRowStd((s) => ({ ...s, [id]: v }));
    setStdAuto((s) => ({ ...s, [id]: false }));
  };

  const changeName = (id, v) => setNames((s) => ({ ...s, [id]: v }));

  /* ---------- 筛选 ---------- */

  const filtered = accounts.filter((a) => {
    if (onlyPending && a.imported) return false;
    const q = keyword.trim().toLowerCase();
    if (!q) return true;
    return `${a.name || ""}${a.acctId || ""}`.toLowerCase().includes(q);
  });

  const importedCount = accounts.filter((a) => a.imported).length;
  const selectableIds = filtered.filter((a) => !a.imported).map((a) => a.acctId);
  const selectedInView = selectableIds.filter((id) => selected.includes(id));
  const allSelected = selectableIds.length > 0 && selectedInView.length === selectableIds.length;
  const someSelected = selectedInView.length > 0 && !allSelected;

  const toggleAll = () => {
    if (allSelected) {
      setSelected((s) => s.filter((id) => !selectableIds.includes(id)));
    } else {
      setSelected((s) => Array.from(new Set([...s, ...selectableIds])));
    }
  };

  const toggleRow = (id) =>
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));

  /* ---------- 批量导入 ---------- */

  const startBatch = async () => {
    const picked = accounts.filter((a) => selected.includes(a.acctId) && !a.imported);
    if (!picked.length) return message.warning("请先勾选要导入的账套");
    setRunning(true);
    let done = 0;
    let fail = 0;
    let aborted = null;

    for (let i = 0; i < picked.length; i += 1) {
      const a = picked[i];
      setProgress({ cur: i + 1, total: picked.length, done, fail });
      setStatus((s) => ({ ...s, [a.acctId]: { state: "run" } }));
      try {
        const d = await api.importOne({
          platform: platform.id,
          acctId: a.acctId,
          companyName: (names[a.acctId] || a.name || "").trim(),
          accountStandard: rowStd[a.acctId] || std,
          vatType: vat,
          standardAuto: stdAuto[a.acctId] !== false,
        });
        if (d && d.standard) setRowStd((s) => ({ ...s, [a.acctId]: d.standard }));
        if (d && d.balanceWarning) message.warning(d.balanceWarning, 8);
        done += 1;
        setStatus((s) => ({ ...s, [a.acctId]: { state: "ok" } }));
        refreshFailures();
      } catch (e) {
        fail += 1;
        setStatus((s) => ({ ...s, [a.acctId]: { state: "fail", msg: e.message } }));
        refreshFailures();   // 失败记录由服务端落盘，这里只做刷新
        if (e.code === "SESSION_EXPIRED" || e.status === 401) {
          aborted = e;
          break;
        }
      }
    }

    setRunning(false);
    setProgress({ cur: picked.length, total: picked.length, done, fail });

    if (aborted) {
      setSess(null);
      Modal.error({
        title: `${platform.name}登录已失效`,
        content: (
          <div>
            <p>{aborted.message}</p>
            <p style={{ color: "#697386", fontSize: 12 }}>
              提示：{platform.name}为单会话策略，在网页端或其他设备登录会使客户端登录失效。请在上方重新登录后继续，
              已完成 {done} 个账套不受影响。
            </p>
          </div>
        ),
      });
      return;
    }
    message[fail ? "warning" : "success"](`批量导入完成：成功 ${done} · 失败 ${fail}`);
  };

  /* ---------- 步骤 ---------- */

  const currentStep = !fxy ? 1 : !sess || !accounts.length ? 2 : 3;

  /* ---------- 渲染 ---------- */

  const canSelectAll = selectableIds.length > 0;

  return (
    <div className="app">
      {/* 顶栏 */}
      <header className="topbar">
        <div className="app__inner topbar__row">
          <span className="topbar__mark">{BRAND.slice(0, 1)}</span>
          <span className="topbar__name">{BRAND}旧账导入</span>
          <span className="topbar__sep" />
          <span className="topbar__tagline">从主流财务软件迁移旧账数据</span>
          <span className="topbar__spacer" />
          <span className="topbar__chip">
            当前来源 <b>{platform.name}</b>
          </span>
          <UpdateCenter />
        </div>
      </header>

      {/* 步骤条 */}
      <nav className="steps" aria-label="导入步骤">
        <div className="app__inner steps__row">
          {STEP_LABELS.map((label, i) => {
            const no = String(i + 1).padStart(2, "0");
            const done = currentStep > i + 1;
            const cur = currentStep === i + 1;
            return (
              <React.Fragment key={label}>
                {i > 0 ? <span className="steps__rule" aria-hidden="true" /> : null}
                <div className={`steps__item${cur ? " steps__item--current" : done ? " steps__item--done" : ""}`}>
                  <span className="steps__no">{no}</span>
                  <span className="steps__label">{label}</span>
                  {done ? <span className="steps__tick" aria-hidden="true">✓</span> : null}
                </div>
              </React.Fragment>
            );
          })}
        </div>
      </nav>

      {/* 两个登录面板 */}
      <div className="config">
        <div className="app__inner config__row">
          {/* 纷析云授权 */}
          <section className="panel" aria-label={`${BRAND}授权`}>
            <div className="panel__head">
              <span className="panel__title">{BRAND}授权</span>
              {fxy ? <Tag tone="green"><IconCheck /> 已授权</Tag> : <Tag tone="gray">待授权</Tag>}
              <span className="topbar__spacer" />
              {fxy ? (
                <span className="panel__meta">
                  <span><b>{fxy.user}</b> @ {fxy.baseUrl}</span>
                </span>
              ) : null}
            </div>

            {fxy ? (
              <>
                <div className="panel__meta">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={fxyForm.remember}
                      onChange={(e) => setFxyForm((s) => ({ ...s, remember: e.target.checked }))}
                    />
                    记住账号密码
                  </label>
                  <button type="button" className="btn btn--ghost" onClick={deauthorizeFx}>重新授权</button>
                </div>
                <div className="panel__fields">
                  <div className="field field--server">
                    <span className="field__label">服务器地址</span>
                    <input className="input" value={fxy.baseUrl} readOnly />
                  </div>
                  <div className="field">
                    <span className="field__label">账号</span>
                    <input className="input" value={fxy.user} readOnly />
                  </div>
                  <div className="field">
                    <span className="field__label">密码</span>
                    <input className="input" type="password" value="·········" readOnly />
                  </div>
                </div>
              </>
            ) : (
              <>
                <div className="panel__meta">填写服务器地址与账号完成授权</div>
                <div className="panel__fields">
                  <div className="field field--server">
                    <span className="field__label">服务器地址</span>
                    <input
                      className="input"
                      value={fxyForm.baseUrl}
                      placeholder="http://localhost:9012"
                      onChange={(e) => setFxyForm((s) => ({ ...s, baseUrl: e.target.value }))}
                    />
                  </div>
                  <div className="field">
                    <span className="field__label">账号</span>
                    <input
                      className="input"
                      value={fxyForm.mobile}
                      placeholder="手机号"
                      onChange={(e) => setFxyForm((s) => ({ ...s, mobile: e.target.value }))}
                    />
                  </div>
                  <div className="field">
                    <span className="field__label">密码</span>
                    <input
                      className="input"
                      type="password"
                      value={fxyForm.password}
                      placeholder="密码"
                      onChange={(e) => setFxyForm((s) => ({ ...s, password: e.target.value }))}
                      onKeyDown={(e) => e.key === "Enter" && authorizeFx()}
                    />
                  </div>
                  <div className="field" style={{ flex: "none" }}>
                    <span className="field__label">&nbsp;</span>
                    <button
                      type="button"
                      className="btn btn--primary"
                      onClick={authorizeFx}
                      disabled={loading.fxy}
                    >
                      {loading.fxy ? "授权中…" : "授权"}
                    </button>
                  </div>
                </div>
                <label className="check" style={{ marginTop: 2 }}>
                  <input
                    type="checkbox"
                    checked={fxyForm.remember}
                    onChange={(e) => setFxyForm((s) => ({ ...s, remember: e.target.checked }))}
                  />
                  记住账号密码
                </label>
              </>
            )}
          </section>

          {/* 来源平台登录 */}
          <section className="panel" aria-label={`${platform.name}登录`}>
            <div className="panel__head">
              <span className="panel__title">来源平台登录 · {platform.name}</span>
              <span className="topbar__spacer" />
              <div className="tabs" role="tablist" aria-label="来源平台">
                {platforms.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    role="tab"
                    aria-selected={p.id === platform.id}
                    className={`tabs__item${p.id === platform.id ? " tabs__item--on" : ""}`}
                    onClick={() => p.id !== platform.id && onPlatformChange(p)}
                  >
                    {p.name}
                  </button>
                ))}
              </div>
            </div>

            {sess ? (
              <>
                <div className="panel__meta">
                  <Tag tone="green"><IconCheck /> 已登录</Tag>
                  {supportsCorp ? (
                    <label className="corp-pick">
                      <span>当前企业</span>
                      {corps.length ? (
                        <select
                          className="select select--inline"
                          value={corpPick ?? curCorpUserId ?? ""}
                          onChange={(e) => changeCorp(e.target.value)}
                          disabled={loading.corp || running}
                          aria-label="切换当前企业"
                          title={`${sess.corpName}${curCorp ? ` · ${curCorp.corpId}` : ""}`}
                        >
                          {corps.map((c) => (
                            <option key={c.userId} value={c.userId}>
                              {c.corpName} · {c.corpId}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <span className="corp-pick__static" title={sess.corpName}>{sess.corpName}</span>
                      )}
                      {loading.corp ? (
                        <span className="corp-pick__hint">切换中…</span>
                      ) : corps.length > 1 ? (
                        <span className="corp-pick__hint">共 {corps.length} 家</span>
                      ) : null}
                    </label>
                  ) : (
                    <span>当前企业 <b>{sess.corpName}</b></span>
                  )}
                  <span className="topbar__spacer" />
                  <button type="button" className="btn btn--link" onClick={switchAccount}>切换账号</button>
                </div>
                <div className="panel__fields">
                  <div className="field">
                    <span className="field__label">账号</span>
                    <input className="input" value={platForm.account || sess.account || ""} readOnly />
                  </div>
                  <div className="field">
                    <span className="field__label">密码</span>
                    <input className="input" type="password" value="·········" readOnly />
                  </div>
                  <div className="field" style={{ flex: "none" }}>
                    <span className="field__label">&nbsp;</span>
                    <button
                      type="button"
                      className="btn btn--ghost"
                      onClick={() => !loading.acct && loadAccounts(false)}
                      disabled={loading.acct}
                    >
                      {loading.acct ? "加载中…" : "重新加载账套"}
                    </button>
                  </div>
                </div>
              </>
            ) : (
              <>
                <div className="panel__meta">
                  {fxy ? "填写账号密码后登录，登录成功将自动加载账套" : `请先完成${BRAND}授权`}
                </div>
                <div className="panel__fields">
                  <div className="field">
                    <span className="field__label">账号</span>
                    <input
                      className="input"
                      value={platForm.account}
                      placeholder={`${platform.name}账号`}
                      onChange={(e) => setPlatForm((s) => ({ ...s, account: e.target.value }))}
                    />
                  </div>
                  <div className="field">
                    <span className="field__label">密码</span>
                    <input
                      className="input"
                      type="password"
                      value={platForm.password}
                      placeholder="密码"
                      onChange={(e) => setPlatForm((s) => ({ ...s, password: e.target.value }))}
                      onKeyDown={(e) => e.key === "Enter" && loginPlatform()}
                    />
                  </div>
                  <div className="field" style={{ flex: "none" }}>
                    <span className="field__label">&nbsp;</span>
                    <button
                      type="button"
                      className="btn btn--primary"
                      onClick={loginPlatform}
                      disabled={loading.platform || !fxy}
                    >
                      {loading.platform ? "登录中…" : "登录并加载账套"}
                    </button>
                  </div>
                </div>
                <div className="login-alt">
                  <label className="check" style={{ marginTop: 2 }}>
                    <input
                      type="checkbox"
                      checked={platForm.remember}
                      onChange={(e) => setPlatForm((s) => ({ ...s, remember: e.target.checked }))}
                    />
                    记住账号密码
                  </label>
                  {(platform.supports || []).includes("qr") ? (
                    <button type="button" className="btn btn--link" onClick={startQrLogin} disabled={!fxy}>
                      微信扫码登录
                    </button>
                  ) : null}
                </div>
              </>
            )}
          </section>
        </div>
      </div>

      {/* 工具栏 */}
      <div className="app__inner toolbar">
        <div className="search">
          <span className="search__icon"><IconSearch /></span>
          <input
            className="input"
            value={keyword}
            placeholder="检索账套名称或 ID"
            onChange={(e) => setKeyword(e.target.value)}
            disabled={running}
          />
        </div>

        <div className="toolbar__switch">
          <Switch
            checked={onlyPending}
            onChange={setOnlyPending}
            disabled={running}
            label="仅看未导入"
          />
          <span className="toolbar__label">仅看未导入</span>
        </div>

        <span className="toolbar__label">默认准则</span>
        <select
          className="select toolbar__select toolbar__select--wide"
          value={std}
          onChange={(e) => {
            const v = e.target.value;
            setStd(v);
            setRowStd((s) =>
              Object.fromEntries(Object.entries(s).map(([k, old]) => [k, stdAuto[k] === false ? old : v]))
            );
          }}
          disabled={running}
          aria-label="默认准则"
        >
          {STANDARDS.map(([v, l]) => (
            <option key={v} value={v}>{l}</option>
          ))}
        </select>

        <span className="toolbar__label">纳税人类型</span>
        <select
          className="select toolbar__select"
          value={vat}
          onChange={(e) => setVat(e.target.value)}
          disabled={running}
          aria-label="纳税人类型"
        >
          {VAT_TYPES.map(([v, l]) => (
            <option key={v} value={v}>{l}</option>
          ))}
        </select>

        <span className="toolbar__spacer" />

        {accounts.length > 0 ? (
          <span className="toolbar__stat num">
            共 <b>{fmtNum(accounts.length)}</b> 个 · 已导入 <b>{fmtNum(importedCount)}</b> · 显示{" "}
            <b>{fmtNum(filtered.length)}</b>
          </span>
        ) : null}
      </div>

      {/* 导入问题记录：常驻可复查（不随 toast 消失） */}
      {failures.length > 0 ? (
        <div className="app__inner failbar" role="status">
          <span className="failbar__dot" aria-hidden="true" />
          <span className="failbar__text">
            导入失败 <b>{failures.length}</b> 个账套
            {failures[0] && failures[0].at ? <span className="failbar__time">· 最近 {fmtTime(failures[0].at)}</span> : null}
          </span>
          <span className="topbar__spacer" />
          <button type="button" className="btn btn--link" onClick={() => setFailOpen(true)}>
            查看失败详情
          </button>
          <button type="button" className="btn btn--link btn--muted" onClick={() => clearIssues("failure")}>
            清空记录
          </button>
        </div>
      ) : null}
      {warnings.length > 0 ? (
        <div className="app__inner failbar failbar--warn" role="status">
          <span className="failbar__dot" aria-hidden="true" />
          <span className="failbar__text">
            导入告警 <b>{warnings.length}</b> 个账套
            {warnings[0] && warnings[0].at ? <span className="failbar__time">· 最近 {fmtTime(warnings[0].at)}</span> : null}
          </span>
          <span className="topbar__spacer" />
          <button type="button" className="btn btn--link" onClick={() => setFailOpen(true)}>
            查看告警详情
          </button>
          <button type="button" className="btn btn--link btn--muted" onClick={() => clearIssues("warning")}>
            清空记录
          </button>
        </div>
      ) : null}

      {/* 账套表格 */}
      <div className="app__inner table-area">
        <div className="table-card">
          <div className="table-scroll">
            {filtered.length === 0 ? (
              <div className="table__empty-wrap">
                <div className="table__empty-title">
                  {acctNotice ? "当前企业未开通云会计" : accounts.length === 0 ? "尚未加载账套" : "没有匹配的账套"}
                </div>
                <div style={{ fontSize: 12.5, color: "var(--sub)" }}>
                  {acctNotice
                    ? "该企业未开通云会计服务，读不到账套列表"
                    : accounts.length === 0
                      ? sess
                        ? "正在加载，或点击「重新加载账套」"
                        : "完成上方两步授权与登录后自动加载"
                      : "试试更换检索关键词，或关闭「仅看未导入」"}
                </div>
                {acctNotice ? (
                  <div style={{ fontSize: 12.5, color: "var(--sub)" }}>
                    {corps.length > 1
                      ? "在「当前企业」下拉切换到已开通云会计的企业，切换后自动加载账套"
                      : "该账号下仅有这一个企业，请联系企业管理员开通云会计"}
                  </div>
                ) : null}
                {accounts.length > 0 ? (
                  <button
                    type="button"
                    className="btn btn--link"
                    style={{ marginTop: 2 }}
                    onClick={() => {
                      setKeyword("");
                      setOnlyPending(false);
                    }}
                  >
                    重置筛选条件
                  </button>
                ) : null}
              </div>
            ) : (
            <table className="table">
              <colgroup>
                {COLS.map((w, i) => (
                  <col key={i} style={{ width: w }} />
                ))}
              </colgroup>
              <thead>
                <tr>
                  <th scope="col" style={{ paddingLeft: 14 }}>
                    <input
                      type="checkbox"
                      className="table__check"
                      checked={allSelected}
                      disabled={!canSelectAll || running}
                      ref={(el) => {
                        if (el) el.indeterminate = someSelected;
                      }}
                      onChange={toggleAll}
                      aria-label="全选当前筛选下未导入的账套"
                    />
                  </th>
                  <th scope="col">账套名称</th>
                  <th scope="col">当前期间</th>
                  <th scope="col">会计准则</th>
                  <th scope="col">新账套单位名称</th>
                  <th scope="col">状态</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((r) => {
                    const id = r.acctId;
                    const checked = selected.includes(id);
                    const st = status[id];
                    const manual = stdAuto[id] === false;
                    const busy = st && st.state === "run";
                    return (
                      <tr
                        key={id}
                        className={`${checked ? "is-selected" : ""}${busy ? " is-busy" : ""}`.trim()}
                      >
                        <td style={{ paddingLeft: 14 }}>
                          <input
                            type="checkbox"
                            className="table__check"
                            checked={checked}
                            disabled={r.imported || running}
                            onChange={() => toggleRow(id)}
                            aria-label={`选择 ${r.name}`}
                            title={r.imported ? "已导入，无需重复导入" : undefined}
                          />
                        </td>
                        <td>
                          <div className="cell-name">
                            <div className="cell-name__line">
                              <span className="cell-name__text" title={r.name}>{r.name}</span>
                              {r.imported ? <Tag tone="green" dot>已导入</Tag> : null}
                            </div>
                            <span className="cell-name__id">ID {id}</span>
                          </div>
                        </td>
                        <td className="num" title={r.currentPeriod ? "当前期间" : "启用期间"}>
                          {r.currentPeriod || r.period || "—"}
                        </td>
                        <td>
                          <div className="cell-rule">
                            <select
                              className="select"
                              value={rowStd[id] || std}
                              onChange={(e) => changeRule(id, e.target.value)}
                              disabled={running || r.imported}
                              aria-label={`会计准则 · ${r.name}`}
                              title={STANDARDS.find(([v]) => v === (rowStd[id] || std))?.[1]}
                            >
                              {STANDARDS.map(([v, l]) => (
                                <option key={v} value={v}>{l}</option>
                              ))}
                            </select>
                            {manual ? <span className="cell-rule__hint cell-rule__hint--manual">手动指定</span> : null}
                          </div>
                        </td>
                        <td>
                          <input
                            className="input"
                            value={names[id] != null ? names[id] : r.name || ""}
                            onChange={(e) => changeName(id, e.target.value)}
                            disabled={running || r.imported}
                            aria-label={`新账套单位名称 · ${r.name}`}
                            title={names[id] != null ? names[id] : r.name}
                          />
                        </td>
                        <td>
                          {r.imported ? (
                            <Tag tone="gray">不参与</Tag>
                          ) : (
                            <StatusCell st={st} onFailDetail={() => setFailOpen(true)} />
                          )}
                        </td>
                      </tr>
                    );
                })}
              </tbody>
            </table>
            )}
          </div>

          {filtered.length > 0 ? (
            <div className="table__hintbar">
              <span>
                {onlyPending || keyword.trim()
                  ? `${keyword.trim() ? `检索「${keyword.trim()}」命中 ${filtered.length} 个` : `仅显示 ${filtered.length} 个未导入账套`}${
                      importedCount ? ` · ${importedCount} 个已导入账套已隐藏` : ""
                    }`
                  : `已显示全部 ${filtered.length} 个账套`}
              </span>
              {onlyPending || keyword.trim() ? (
                <button
                  type="button"
                  className="btn btn--link"
                  onClick={() => {
                    setKeyword("");
                    setOnlyPending(false);
                  }}
                >
                  {keyword.trim() ? "清除检索" : `查看全部 ${accounts.length} 个账套`}
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      {/* 底部操作条 */}
      <footer className="footer">
        <div className="app__inner footer__row">
          <button
            type="button"
            className="btn btn--primary"
            onClick={startBatch}
            disabled={running || selected.filter((id) => !accounts.find((a) => a.acctId === id)?.imported).length === 0}
          >
            {running ? "导入中…" : "开始批量导入"}
          </button>
          <span className="footer__count">
            已选 <b>{fmtNum(selected.filter((id) => !accounts.find((a) => a.acctId === id)?.imported).length)}</b> 个账套
          </span>
          <span className="footer__spacer" />
          {progress ? (
            <>
              <span className="footer__progress">
                进度 {progress.cur}/{progress.total} · 成功 {progress.done} · 失败 {progress.fail}
              </span>
              <span className="progressbar">
                <span
                  className="progressbar__fill"
                  style={{ width: `${progress.total ? (progress.cur / progress.total) * 100 : 0}%` }}
                />
              </span>
            </>
          ) : (
            <span className="footer__progress">就绪</span>
          )}
        </div>
      </footer>

      <Modal
        open={qrOpen}
        onCancel={closeQrModal}
        footer={null}
        width={380}
        centered
        title={`微信扫码登录 · ${platform.name}`}
      >
        <div className="qr-login">
          <div className="qr-login__box">
            {qr ? (
              <img className="qr-login__img" src={qr.image} alt="微信扫码登录二维码" />
            ) : (
              <div className="qr-login__placeholder">{qrLoading ? "正在获取二维码…" : "二维码已失效"}</div>
            )}
          </div>
          <p className="qr-login__tip">
            {qr ? "用微信扫一扫，在小程序里确认登录" : "请点击下方刷新重新获取二维码"}
          </p>
          <p className="qr-login__sub">免密码登录，不消耗密码登录次数；二维码约 2 分钟有效</p>
          <div className="qr-login__actions">
            <button type="button" className="btn btn--ghost" onClick={startQrLogin} disabled={qrLoading}>
              {qrLoading ? "获取中…" : "刷新二维码"}
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={failOpen}
        onCancel={() => setFailOpen(false)}
        footer={null}
        width={660}
        title={`导入问题记录（失败 ${failures.length} · 告警 ${warnings.length}）`}
        styles={{ body: { paddingTop: 4 } }}
      >
        <div className="fail-list">
          {failures.length ? <div className="fail-section">导入失败</div> : null}
          {failures.map((f) => (
            <div className="fail-item" key={`f-${f.acctId}-${f.at}`}>
              <div className="fail-item__head">
                <b>{f.name || f.acctId}</b>
                <span className="fail-item__id">ID {f.acctId}</span>
                {f.code ? <Tag tone="gray">{f.code}</Tag> : null}
                <span className="fail-item__time">{fmtTime(f.at)}</span>
              </div>
              <div className="fail-item__msg">{f.msg}</div>
            </div>
          ))}
          {warnings.length ? <div className="fail-section fail-section--warn">导入告警（数据质量问题，未阻断导入）</div> : null}
          {warnings.map((f) => (
            <div className="fail-item fail-item--warn" key={`w-${f.acctId}-${f.at}`}>
              <div className="fail-item__head">
                <b>{f.name || f.acctId}</b>
                <span className="fail-item__id">ID {f.acctId}</span>
                <span className="fail-item__time">{fmtTime(f.at)}</span>
              </div>
              <div className="fail-item__msg">{f.msg}</div>
            </div>
          ))}
        </div>
        <div className="fail-actions">
          <button type="button" className="btn btn--ghost" onClick={copyIssues}>
            复制全部
          </button>
          {failures.length ? (
            <button type="button" className="btn btn--ghost" onClick={() => clearIssues("failure")}>
              清空失败记录
            </button>
          ) : null}
          {warnings.length ? (
            <button type="button" className="btn btn--ghost" onClick={() => clearIssues("warning")}>
              清空告警记录
            </button>
          ) : null}
        </div>
      </Modal>
    </div>
  );
}