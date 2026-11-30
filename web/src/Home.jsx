import React from "react";
import { Avatar, Card, Col, Row, Space, Tag, Typography } from "antd";
import { BRAND } from "./brand.js";

const PLATFORMS = [
  { key: "nmy", name: "柠檬云", color: "#5BB85C", off: true },
  { key: "hkj", name: "用友好会计", color: "#29B6F6", off: true },
  { key: "jdy", name: "金蝶精斗云", color: "#3D7EFF", off: false, sub: "账号授权 · 批量直连导入" },
  { key: "zwy", name: "金蝶账无忧", color: "#7E57C2", off: true },
  { key: "gen", name: "通用导入", color: "#90A4AE", off: true },
];

export default function Home({ onJdy }) {
  return (
    <>
      <Typography.Title level={4} style={{ marginTop: 0 }}>旧账导入</Typography.Title>
      <Typography.Paragraph type="secondary">
        选择来源平台。精斗云支持账号授权后批量直连导入；其余平台请在{BRAND}网页端使用文件导入。
      </Typography.Paragraph>
      <Row gutter={[12, 12]}>
        {PLATFORMS.map((p) => (
          <Col xs={24} sm={12} md={8} key={p.key}>
            <Card
              hoverable={!p.off}
              onClick={p.off ? undefined : onJdy}
              style={p.off ? { opacity: 0.55, cursor: "default" } : undefined}
              styles={{ body: { padding: 18 } }}
            >
              <Space size={12}>
                <Avatar shape="square" size={40} style={{ background: p.color, flex: "none" }}>
                  {p.name.slice(0, 1)}
                </Avatar>
                <div>
                  <div style={{ fontWeight: 600 }}>{p.name}</div>
                  {p.off
                    ? <Tag style={{ marginTop: 4 }}>网页端文件导入</Tag>
                    : <Typography.Text type="secondary" style={{ fontSize: 12 }}>{p.sub}</Typography.Text>}
                </div>
              </Space>
            </Card>
          </Col>
        ))}
      </Row>
    </>
  );
}