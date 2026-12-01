import React, { useEffect, useState } from "react";
import { Avatar, Card, Col, Row, Space, Tag, Typography } from "antd";
import { api } from "./api.js";
import { BRAND } from "./brand.js";

export default function Home({ onPick }) {
  const [platforms, setPlatforms] = useState([]);

  useEffect(() => {
    api.platforms().then((d) => setPlatforms(d.platforms || [])).catch(() => {});
  }, []);

  return (
    <>
      <Typography.Title level={4} style={{ marginTop: 0 }}>旧账导入</Typography.Title>
      <Typography.Paragraph type="secondary">
        选择来源平台。已支持的平台可账号授权后批量直连导入；其余平台请在{BRAND}网页端使用文件导入。
      </Typography.Paragraph>
      <Row gutter={[12, 12]}>
        {platforms.map((p) => (
          <Col xs={24} sm={12} md={8} key={p.id}>
            <Card
              hoverable={p.available}
              onClick={p.available ? () => onPick(p) : undefined}
              style={p.available ? undefined : { opacity: 0.55, cursor: "default" }}
              styles={{ body: { padding: 18 } }}
            >
              <Space size={12}>
                <Avatar shape="square" size={40} style={{ background: p.color, flex: "none" }}>
                  {p.name.slice(0, 1)}
                </Avatar>
                <div>
                  <div style={{ fontWeight: 600 }}>{p.name}</div>
                  {p.available
                    ? <Typography.Text type="secondary" style={{ fontSize: 12 }}>{p.sub}</Typography.Text>
                    : <Tag style={{ marginTop: 4 }}>网页端文件导入</Tag>}
                </div>
              </Space>
            </Card>
          </Col>
        ))}
      </Row>
    </>
  );
}