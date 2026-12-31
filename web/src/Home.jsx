import React from "react";
import TopBar from "./TopBar.jsx";
import UpdateCenter from "./UpdateCenter.jsx";
import AuthControl from "./AuthControl.jsx";
import { Tag } from "./ui.jsx";
import jdyLogo from "./assets/platforms/jdy.png";
import nmyLogo from "./assets/platforms/nmy.png";
import nuoLogo from "./assets/platforms/nuo.png";
import jcLogo from "./assets/platforms/jc.png";
import yqLogo from "./assets/platforms/yq.png";

const PLATFORM_LOGOS = { jdy: jdyLogo, nmy: nmyLogo, nuo: nuoLogo, jc: jcLogo, yq: yqLogo };

/**
 * 入口页：只做一件事——选择来源平台。
 * 纷析云登录放在顶栏（AuthControl）：登录一次，所有来源平台共用。
 */
export default function Home({
  platforms,
  statuses = {},
  lastId,
  onPick,
  auth,
}) {
  return (
    <div className="app">
      <TopBar
        right={
          <>
            <UpdateCenter />
            <AuthControl {...auth} />
          </>
        }
      />

      <main className="home">
        <div className="app__inner home__inner">
          <section className="plist" aria-labelledby="plat-title">
            <div className="plist__head">
              <h1 className="plist__title" id="plat-title">来源平台</h1>
              <span className="plist__count">{platforms.length ? `共 ${platforms.length} 个` : "—"}</span>
            </div>

            {platforms.length === 0 ? (
              <p className="plist__empty">正在加载来源平台…</p>
            ) : (
              platforms.map((p) => {
                const st = statuses[p.id];
                return (
                  <button key={p.id} type="button" className="prow" onClick={() => onPick(p)}>
                    <span className="prow__mark" aria-hidden="true">
                      {PLATFORM_LOGOS[p.id] ? (
                        <img src={PLATFORM_LOGOS[p.id]} alt="" />
                      ) : (
                        p.name.slice(0, 1)
                      )}
                    </span>
                    <span className="prow__body">
                      <span className="prow__row">
                        <span className="prow__name">{p.name}</span>
                        {lastId === p.id ? <span className="prow__last">上次使用</span> : null}
                      </span>
                      <span className={`prow__sub${st && st.state === "ok" ? " prow__sub--on" : ""}`}>
                        {st && st.state === "ok"
                          ? st.corpName || "已登录，进入后可切换企业"
                          : st && st.state === "invalid"
                            ? "平台会话已失效，进入后重新登录"
                            : p.sub || "账号授权 · 批量直连导入"}
                      </span>
                    </span>
                    {st && st.state === "ok" ? <Tag tone="green" dot>已登录</Tag> : null}
                    {st && st.state === "invalid" ? <Tag tone="red" dot>会话失效</Tag> : null}
                    {!st ? <Tag tone="gray" dot>未登录</Tag> : null}
                  </button>
                );
              })
            )}

            <p className="plist__foot">更多来源平台接入后会出现在这里。</p>
          </section>
        </div>
      </main>
    </div>
  );
}
