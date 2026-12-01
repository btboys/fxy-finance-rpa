import React, { useEffect, useState } from "react";
import { api } from "./api.js";
import Workbench from "./Workbench.jsx";

/**
 * 单页工作台：平台切换内嵌在「来源平台登录」卡内，不再有独立首页。
 * 平台列表由后端注册表驱动（GET /api/platforms）。
 */
export default function App() {
  const [platforms, setPlatforms] = useState([]);
  const [platform, setPlatform] = useState(null);

  useEffect(() => {
    api
      .platforms()
      .then((d) => {
        const list = d.platforms || [];
        setPlatforms(list);
        // 默认选中上次使用的平台；否则优先金蝶精斗云（主力平台）
        const saved = localStorage.getItem("fxy.lastPlatform");
        const preferred =
          list.find((p) => p.id === saved) || list.find((p) => p.id === "jdy") || list[0];
        if (preferred) setPlatform(preferred);
      })
      .catch(() => {});
  }, []);

  if (!platform) {
    return (
      <div style={{ display: "flex", height: "100%", alignItems: "center", justifyContent: "center" }}>
        <span style={{ fontSize: 13.5, color: "#697386" }}>
          {platforms.length === 0 ? "正在加载来源平台…" : "请选择来源平台"}
        </span>
      </div>
    );
  }

  return (
    <Workbench
      platforms={platforms}
      platform={platform}
      onPlatformChange={(p) => {
        localStorage.setItem("fxy.lastPlatform", p.id);
        setPlatform(p);
      }}
    />
  );
}