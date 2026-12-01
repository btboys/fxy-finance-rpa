import React from "react";
import { BRAND } from "./brand.js";

/** 顶栏：左侧品牌区（工作台额外挂当前位置），右侧由页面决定（版本 + 纷析云登录）。 */
export default function TopBar({ left, right }) {
  return (
    <header className="topbar">
      <div className="app__inner topbar__row">
        <span className="topbar__mark">{BRAND.slice(0, 1)}</span>
        <span className="topbar__name">{BRAND}旧账导入</span>
        <span className="topbar__sep" />
        <span className="topbar__tagline">从主流财务软件迁移旧账数据</span>
        {left ? (
          <>
            <span className="topbar__sep" aria-hidden="true" />
            {left}
          </>
        ) : null}
        <span className="topbar__spacer" />
        {right}
      </div>
    </header>
  );
}
