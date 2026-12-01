import React from "react";
import { createRoot } from "react-dom/client";
import { ConfigProvider, App as AntApp } from "antd";
import zhCN from "antd/locale/zh_CN";
import "antd/dist/reset.css";
import "./styles.css";
import App from "./App.jsx";

// 仅保留 antd 的 message / Modal（提示与会话失效弹窗），
// 其余界面元素全部按设计系统手写，避免默认样式干扰版式。
createRoot(document.getElementById("root")).render(
  <ConfigProvider
    locale={zhCN}
    theme={{
      token: {
        colorPrimary: "#0A6CFF",
        colorPrimaryHover: "#095CDB",
        borderRadius: 8,
        controlHeight: 32,
        fontSize: 13.5,
        colorText: "#0A2540",
        colorTextPlaceholder: "#9AA5B4",
        colorBorder: "#CDD5E0",
        fontFamily:
          'Inter, "Noto Sans SC", -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif',
      },
      components: {
        // 开关沿用设计稿尺寸（36×20），antd 默认 44×22 偏大
        Switch: { trackHeight: 20, trackMinWidth: 36, handleSize: 16 },
      },
    }}
  >
    <AntApp>
      <App />
    </AntApp>
  </ConfigProvider>
);