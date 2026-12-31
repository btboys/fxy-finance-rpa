import React, { useCallback, useEffect, useRef, useState } from "react";
import { Checkbox, Input, Modal, Select, Switch, message } from "antd";
import { api } from "./api.js";
import { BRAND } from "./brand.js";
import UpdateCenter from "./UpdateCenter.jsx";
import AuthControl from "./AuthControl.jsx";
import TopBar from "./TopBar.jsx";
import { IconSearch, Tag } from "./ui.jsx";

/* ============================================================
   设计方向：理性工具（Stripe 派）
   - 唯一强调色用于主按钮 / 选中 / 进度 / 当前步骤
   - 顶部品牌区 56px + 排印式步骤条 52px
   - 平台在入口页选定；纷析云授权在入口页做一次，各平台共用，这里不再重复
   ============================================================ */

const STANDARDS = [
  ["SMALL_BUSINESS", "小企业会计准则"],
  ["BUSINESS", "企业会计准则"],
  ["BUSINESS20191", "企业会计准则(2019未执行新准则)"],
  ["BUSINESS20192", "企业会计准则(2019已执行新准则)"],
  ["NONGOVERNMENTAL", "民间非营利组织会计制度"],
  ["FARMER", "农民专业合作社财务会计制度"],
  ["TRADE_UNION", "工会会计制度"],
  ["GOVERNMENT", "政府会计制度（财务会计）"],
];

const VAT_TYPES = [
  ["SMALL_SCALE", "小规模纳税人"],
  ["COMMONLY", "一般纳税人"],
];

/* 表格列宽（与 A 版设计稿一致，名称列已加宽以容纳 tag） */
const COLS = [44, "auto", 112, 232, 248, 104];

function fmtNum(n) {
  return Number(n || 0).toLocaleString("zh-CN");
}

/* ---------------- 小组件 ---------------- */

function StatusCell({ st, onFailDetail }) {
  if (!st) return <Tag tone="gray" dot>等待</Tag>;
  if (st.state === "run") return <Tag tone="blue" dot>导入中…</Tag>;
  if (st.state === "ok") {
    const extra = [
      st.invoices ? `发票 ${st.invoices}` : null,
      st.expenses ? `费用单据 ${st.expenses}` : null,
      st.journals ? `日记账 ${st.journals}` : null,
      st.assets ? `资产 ${st.assets}` : null,
    ].filter(Boolean).join(" · ");
    return (
      <span title={extra ? `已迁移：${extra}` : undefined}>
        <Tag tone="green" dot>成功</Tag>
      </span>
    );
  }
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

export default function Workbench({ platform, fxy, auth, onOpenAuth, onBack }) {
  // 来源平台登录
  const [sess, setSess] = useState(null);
  const [platForm, setPlatForm] = useState({ account: "", password: "", vcode: "", remember: true });
  const [captchaImg, setCaptchaImg] = useState(null);   // 图形验证码 data URI（能力 captcha）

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
    setPlatForm({ account: "", password: "", vcode: "", remember: true });
    setCaptchaImg(null);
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

  const hasCaptcha = (platform.supports || []).includes("captcha");

  /* 图形验证码：每次登录前取一张，登录失败后自动刷新 */
  const loadCaptcha = useCallback(async () => {
    if (!hasCaptcha) return;
    try {
      const d = await api.platformCaptcha(platform.id);
      setCaptchaImg(d.image);
    } catch (e) {
      message.error(e.message);
    }
  }, [platform.id, hasCaptcha]);

  useEffect(() => {
    if (hasCaptcha && !sess) loadCaptcha();
  }, [hasCaptcha, sess, loadCaptcha]);

  /* ---------- 授权与登录 ---------- */

  const loginPlatform = async () => {
    if (!fxy) return message.error(`请先在入口页完成${BRAND}账号授权`);
    if (!platForm.account.trim() || !platForm.password) return message.error(`请输入${platform.name}账号和密码`);
    if (hasCaptcha && !platForm.vcode.trim()) return message.error("请输入图形验证码");
    setLoad("platform", true);
    try {
      const d = await api.platformLogin(platform.id, {
        account: platForm.account.trim(),
        password: platForm.password,
        vcode: platForm.vcode.trim(),
        remember: platForm.remember,
      });
      setSess({
        corpName: (d.corp && d.corp.corpName) || `${platform.name}已登录`,
        account: platForm.account.trim() || (d.corp && d.corp.loginAccount) || "",
      });
      setPlatForm((s) => ({ ...s, password: "", vcode: "" }));
      message.success(`${platform.name}登录成功`);
    } catch (e) {
      // 验证码一次性：换图并清掉旧码，否则重试必然再报「验证码错误」
      setPlatForm((s) => ({ ...s, vcode: "" }));
      loadCaptcha();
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
  const selectableIds = filtered.filter((a) => !a.imported && !a.uninitialized).map((a) => a.acctId);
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

  const toggleRow = (id) => {
    if (accounts.find((a) => a.acctId === id)?.uninitialized) return;
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
  };

  /* ---------- 批量导入 ---------- */

  const startBatch = async () => {
    const picked = accounts.filter((a) => selected.includes(a.acctId) && !a.imported && !a.uninitialized);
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
        if (d && d.notice) message.info(d.notice, 8);
        if (d && Array.isArray(d.warnings)) d.warnings.forEach((w) => message.warning(w, 10));
        done += 1;
        setStatus((s) => ({ ...s, [a.acctId]: { state: "ok", invoices: (d && d.invoices) || 0, expenses: (d && d.expenses) || 0, journals: (d && d.journals) || 0, assets: (d && d.assets) || 0 } }));
        // 已导入标记同步进列表：工具栏计数、名称旁 tag、勾选状态即时更新（不必等重新加载）
        setAccounts((list) => list.map((x) => (x.acctId === a.acctId ? { ...x, imported: true } : x)));
        setSelected((ids) => ids.filter((id) => id !== a.acctId));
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
    message[fail ? "warning" : "success"](
      `批量导入完成：成功 ${done} · 失败 ${fail}`
    );
  };

  /* ---------- 渲染 ---------- */

  const canSelectAll = selectableIds.length > 0;

  return (
    <div className="app">
      {/* 顶栏：左侧当前位置（可回入口页），右侧版本 + 共用的纷析云登录态 */}
      <TopBar
        left={
          <nav className="crumb" aria-label="当前位置">
            <button type="button" className="crumb__back" onClick={onBack} disabled={running}>平台选择</button>
            <span className="crumb__sep" aria-hidden="true">/</span>
            <span className="crumb__cur">{platform.name}</span>
          </nav>
        }
        right={
          <>
            <UpdateCenter disabled={running} />
            <AuthControl {...auth} disabled={running} />
          </>
        }
      />

      {/* 来源平台登录条：纷析云授权已在入口页完成（各平台共用），这里只处理本平台账号 */}
      <div className="config">
        <div className="app__inner">
          <section className="panel panel--bar" aria-label={`${platform.name}登录`}>
            <div className="panel__left">
              <span className="panel__title">{platform.name}</span>
              {sess ? <Tag tone="green" dot>已登录</Tag> : <Tag tone="gray" dot>未登录</Tag>}

              {sess && supportsCorp ? (
                <label className="corp-pick">
                  <span>当前企业</span>
                  {corps.length ? (
                    <Select
                      className="corp-select"
                      size="small"
                      value={corpPick ?? curCorpUserId}
                      onChange={changeCorp}
                      disabled={loading.corp || running}
                      aria-label="切换当前企业"
                      popupMatchSelectWidth={340}
                      options={corps.map((c) => ({
                        value: c.userId,
                        label: `${c.corpName} · ${c.corpId}`,
                      }))}
                    />
                  ) : (
                    <span className="corp-pick__static" title={sess.corpName}>{sess.corpName}</span>
                  )}
                  {loading.corp ? (
                    <span className="corp-pick__hint">切换中…</span>
                  ) : corps.length > 1 ? (
                    <span className="corp-pick__hint">共 {corps.length} 家</span>
                  ) : null}
                </label>
              ) : null}

              {sess && !supportsCorp ? (
                <span className="panel__meta">当前企业 <b>{sess.corpName}</b></span>
              ) : null}

              {sess && (sess.account || platForm.account) ? (
                <span className="panel__meta">账号 <b>{sess.account || platForm.account}</b></span>
              ) : null}
            </div>

            {sess ? (
              <div className="panel__right">
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => !loading.acct && loadAccounts(false)}
                  disabled={loading.acct || running}
                >
                  {loading.acct ? "加载中…" : "重新加载账套"}
                </button>
                <button
                  type="button"
                  className="btn btn--link"
                  onClick={switchAccount}
                  disabled={running}
                >
                  切换账号
                </button>
              </div>
            ) : fxy ? (
              <div className="panel__right">
                <Input
                  className="panel__in"
                  value={platForm.account}
                  placeholder={`${platform.name}账号`}
                  aria-label={`${platform.name}账号`}
                  onChange={(e) => setPlatForm((s) => ({ ...s, account: e.target.value }))}
                />
                <Input.Password
                  className="panel__in panel__in--pwd"
                  value={platForm.password}
                  placeholder="密码"
                  aria-label="密码"
                  onChange={(e) => setPlatForm((s) => ({ ...s, password: e.target.value }))}
                  onKeyDown={(e) => e.key === "Enter" && loginPlatform()}
                />
                {hasCaptcha ? (
                  <span className="panel__captcha">
                    <Input
                      className="panel__in panel__in--vcode"
                      value={platForm.vcode}
                      placeholder="图形验证码"
                      aria-label="图形验证码"
                      onChange={(e) => setPlatForm((s) => ({ ...s, vcode: e.target.value }))}
                      onKeyDown={(e) => e.key === "Enter" && loginPlatform()}
                    />
                    <button
                      type="button"
                      className="panel__capimg"
                      onClick={loadCaptcha}
                      title="看不清？换一张"
                    >
                      {captchaImg ? <img src={captchaImg} alt="图形验证码" /> : "换一张"}
                    </button>
                  </span>
                ) : null}
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={loginPlatform}
                  disabled={loading.platform}
                >
                  {loading.platform ? "登录中…" : "登录并加载账套"}
                </button>
                <Checkbox
                  checked={platForm.remember}
                  onChange={(e) => setPlatForm((s) => ({ ...s, remember: e.target.checked }))}
                >
                  记住账号密码
                </Checkbox>
                {(platform.supports || []).includes("qr") ? (
                  <button type="button" className="btn btn--link" onClick={startQrLogin}>
                    微信扫码登录
                  </button>
                ) : null}
              </div>
            ) : (
              <div className="panel__right">
                <span className="panel__meta">尚未登录{BRAND}账号</span>
                <button type="button" className="btn btn--ghost" onClick={onOpenAuth}>登录{BRAND}</button>
              </div>
            )}
          </section>
        </div>
      </div>

      {/* 工具栏 */}
      <div className="app__inner toolbar">
        <div className="search">
          <Input
            value={keyword}
            placeholder="检索账套名称或 ID"
            prefix={<IconSearch />}
            allowClear
            onChange={(e) => setKeyword(e.target.value)}
            disabled={running}
          />
        </div>

        <div className="toolbar__switch">
          <Switch
            checked={onlyPending}
            onChange={setOnlyPending}
            disabled={running}
            aria-label="仅看未导入"
          />
          <span className="toolbar__label">仅看未导入</span>
        </div>

        <span className="toolbar__label">默认准则</span>
        <Select
          className="toolbar__select toolbar__select--wide"
          value={std}
          onChange={(v) => {
            setStd(v);
            setRowStd((s) =>
              Object.fromEntries(Object.entries(s).map(([k, old]) => [k, stdAuto[k] === false ? old : v]))
            );
          }}
          options={STANDARDS.map(([value, label]) => ({ value, label }))}
          disabled={running}
          aria-label="默认准则"
          popupMatchSelectWidth={280}
        />

        <span className="toolbar__label">纳税人类型</span>
        <Select
          className="toolbar__select"
          value={vat}
          onChange={setVat}
          options={VAT_TYPES.map(([value, label]) => ({ value, label }))}
          disabled={running}
          aria-label="纳税人类型"
        />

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
        <div className="app__inner">
          <div className="failbar" role="status">
            <span className="failbar__dot" aria-hidden="true" />
            <span className="failbar__text">
              导入失败 <b>{failures.length}</b> 个账套
              {failures[0] && failures[0].at ? (
                <span className="failbar__time">· 最近 {fmtTime(failures[0].at)}</span>
              ) : null}
            </span>
            <span className="topbar__spacer" />
            <button type="button" className="btn btn--link" onClick={() => setFailOpen(true)}>
              查看失败详情
            </button>
            <button type="button" className="btn btn--link btn--muted" onClick={() => clearIssues("failure")}>
              清空记录
            </button>
          </div>
        </div>
      ) : null}
      {warnings.length > 0 ? (
        <div className="app__inner">
          <div className="failbar failbar--warn" role="status">
            <span className="failbar__dot" aria-hidden="true" />
            <span className="failbar__text">
              导入告警 <b>{warnings.length}</b> 个账套
              {warnings[0] && warnings[0].at ? (
                <span className="failbar__time">· 最近 {fmtTime(warnings[0].at)}</span>
              ) : null}
            </span>
            <span className="topbar__spacer" />
            <button type="button" className="btn btn--link" onClick={() => setFailOpen(true)}>
              查看告警详情
            </button>
            <button type="button" className="btn btn--link btn--muted" onClick={() => clearIssues("warning")}>
              清空记录
            </button>
          </div>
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
                        : `登录${platform.name}账号后自动加载账套`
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
                    <Checkbox
                      checked={allSelected}
                      indeterminate={someSelected}
                      disabled={!canSelectAll || running}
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
                          <Checkbox
                            checked={checked}
                            disabled={r.imported || r.uninitialized || running}
                            onChange={() => toggleRow(id)}
                            aria-label={`选择 ${r.name}`}
                            title={r.uninitialized ? "亿企代账侧尚未建账，无需导入" : (r.imported ? "已导入，无需重复导入" : undefined)}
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
                        <td className="num" title={r.uninitialized ? "亿企代账侧尚未建账" : (r.currentPeriod ? "当前期间" : "启用期间")}>
                          {r.uninitialized ? "未建账" : (r.currentPeriod || r.period || "—")}
                        </td>
                        <td>
                          <div className="cell-rule">
                            <Select
                              className="cell-select"
                              value={rowStd[id] || std}
                              onChange={(v) => changeRule(id, v)}
                              disabled={running || r.imported}
                              aria-label={`会计准则 · ${r.name}`}
                              popupMatchSelectWidth={280}
                              options={STANDARDS.map(([value, label]) => ({ value, label }))}
                            />
                            {manual ? <span className="cell-rule__hint cell-rule__hint--manual">手动指定</span> : null}
                          </div>
                        </td>
                        <td>
                          <Input
                            value={names[id] != null ? names[id] : r.name || ""}
                            onChange={(e) => changeName(id, e.target.value)}
                            disabled={running || r.imported}
                            aria-label={`新账套单位名称 · ${r.name}`}
                            title={names[id] != null ? names[id] : r.name}
                          />
                        </td>
                        <td>
                          {r.uninitialized ? (
                            <Tag tone="gray">未建账</Tag>
                          ) : r.imported && !st ? (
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
