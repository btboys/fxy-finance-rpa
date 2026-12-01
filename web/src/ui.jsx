import React from "react";

/* 设计系统内的通用原子组件：入口页与工作台共用，避免两套写法漂移。 */

export function IconSearch() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="7" cy="7" r="4.6" stroke="currentColor" strokeWidth="1.5" />
      <path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}

export function Tag({ tone = "gray", dot, children, title }) {
  return (
    <span className={`tag tag--${tone}`} title={title}>
      {dot ? <span className="tag__dot" /> : null}
      {children}
    </span>
  );
}
