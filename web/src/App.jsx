import React, { useCallback, useEffect, useState } from "react";
import { message } from "antd";
import { api } from "./api.js";
import { BRAND } from "./brand.js";
import Home from "./Home.jsx";
import Workbench from "./Workbench.jsx";

/**
 * 入口页 + 工作台两级结构：
 * - 纷析云授权属于客户端级（一个会话，所有来源平台共用），入口统一在顶栏的 AuthControl；
 * - 平台选择是入口；选定平台后才进入该平台的登录与导入工作台。
 */
export default function App() {
  const [platforms, setPlatforms] = useState([]);
  const [platform, setPlatform] = useState(null);   // null = 停在入口页
  const [fxy, setFxy] = useState(null);             // 纷析云授权态（跨平台共用）
  const [statuses, setStatuses] = useState({});     // 入口页各平台登录态
  const [loadingFxy, setLoadingFxy] = useState(false);
  const [authOpen, setAuthOpen] = useState(false);   // 顶栏登录弹窗
  const [lastId] = useState(() => localStorage.getItem("fxy.lastPlatform") || "");
  const [fxyForm, setFxyForm] = useState({
    baseUrl: localStorage.getItem("fxy.base") || import.meta.env.VITE_FXY_BASE_URL || "",
    mobile: "",
    password: "",
    remember: true,
  });

  /* 各来源平台登录态：只查已登录的平台，用于入口页卡片回显企业名 */
  const loadStatuses = useCallback((ids) => {
    if (!ids || !ids.length) {
      setStatuses({});
      return;
    }
    Promise.all(
      ids.map((id) =>
        api
          .platformMe(id)
          .then((r) => [id, { state: "ok", corpName: (r.corp && r.corp.corpName) || "" }])
          .catch((e) => [id, { state: e.status === 409 ? "invalid" : "ok", corpName: "" }])
      )
    ).then((rows) => setStatuses(Object.fromEntries(rows)));
  }, []);

  const refreshAuth = useCallback(
    () =>
      api
        .fxyMe()
        .then((me) => {
          if (!me.authorized) {
            setFxy(null);
            loadStatuses([]);
            return;
          }
          setFxy({ user: me.user, baseUrl: me.baseUrl });
          loadStatuses(me.platforms || []);
        })
        .catch(() => setFxy(null)),
    [loadStatuses]
  );

  useEffect(() => {
    api.platforms().then((d) => setPlatforms(d.platforms || [])).catch(() => {});
    refreshAuth();
  }, [refreshAuth]);

  const authorize = async () => {
    const { baseUrl, mobile, password, remember } = fxyForm;
    if (!/^https?:\/\//.test(baseUrl.trim())) {
      message.error("服务器地址需以 http:// 或 https:// 开头");
      return false;
    }
    if (!mobile.trim() || !password) {
      message.error(`请输入${BRAND}账号和密码`);
      return false;
    }
    setLoadingFxy(true);
    try {
      const d = await api.fxyLogin({ baseUrl: baseUrl.trim(), mobile: mobile.trim(), password, remember });
      localStorage.setItem("fxy.base", d.baseUrl);
      setFxy({ user: d.user, baseUrl: d.baseUrl });
      setFxyForm((s) => ({ ...s, password: "" }));
      message.success(`${BRAND}账号授权成功`);
      refreshAuth();
      return true;
    } catch (e) {
      message.error(e.message);
      return false;
    } finally {
      setLoadingFxy(false);
    }
  };

  const deauthorize = () => {
    api.fxyLogout().catch(() => {});
    setFxy(null);
    setStatuses({});
    setFxyForm((s) => ({ ...s, password: "" }));
  };

  const auth = {
    fxy,
    form: fxyForm,
    setForm: setFxyForm,
    onAuthorize: authorize,
    onDeauthorize: deauthorize,
    loading: loadingFxy,
    open: authOpen,
    onOpenChange: setAuthOpen,
  };

  const pickPlatform = (p) => {
    localStorage.setItem("fxy.lastPlatform", p.id);
    setPlatform(p);
  };

  if (platform) {
    return (
      <Workbench
        key={platform.id}
        platform={platform}
        fxy={fxy}
        auth={auth}
        onOpenAuth={() => setAuthOpen(true)}
        onBack={() => {
          setPlatform(null);
          refreshAuth();
        }}
      />
    );
  }

  return (
    <Home
      platforms={platforms}
      statuses={statuses}
      lastId={lastId}
      onPick={pickPlatform}
      auth={auth}
    />
  );
}
