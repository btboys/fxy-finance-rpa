import React, { useEffect, useState } from "react";
import { Button, Layout, Space, Typography } from "antd";
import { api } from "./api.js";
import { APP_NAME, BRAND } from "./brand.js";
import Home from "./Home.jsx";
import ImportFlow from "./ImportFlow.jsx";

const { Header, Content } = Layout;

export default function App() {
  const [platform, setPlatform] = useState(null);
  const [hasWorkbench, setHasWorkbench] = useState(false);

  useEffect(() => {
    api.platformMe("jdy").then(() => setHasWorkbench(true)).catch(() => {});
  }, []);

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Header style={{
        display: "flex", alignItems: "center", background: "#fff",
        borderBottom: "1px solid #e2e4e9", paddingInline: 20, height: 48, lineHeight: "48px",
      }}>
        <Typography.Text strong style={{ fontSize: 14 }}>{APP_NAME}</Typography.Text>
        <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 10 }}>
          从主流财务软件迁移旧账数据到{BRAND}
        </Typography.Text>
        <span style={{ flex: 1 }} />
        {hasWorkbench && (
          <Button size="small" onClick={() => { window.location.href = "/workbench.html"; }}>
            精斗云工作台 →
          </Button>
        )}
      </Header>
      <Content style={{ padding: 24, maxWidth: 980, width: "100%", margin: "0 auto" }}>
        {platform === null
          ? <Home onPick={setPlatform} />
          : <ImportFlow platform={platform} onBack={() => setPlatform(null)} />}
      </Content>
    </Layout>
  );
}