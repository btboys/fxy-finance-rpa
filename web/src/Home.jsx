import React, { useEffect, useState } from "react";
import { Avatar, Card, Col, Empty, Row, Space, Typography } from "antd";
import { api } from "./api.js";

export default function Home({ onPick }) {
  const [platforms, setPlatforms] = useState([]);

  useEffect(() => {
    api.platforms().then((d) => setPlatforms(d.platforms || [])).catch(() => {});
  }, []);

  return (
    <>
      <Typography.Title level={4} style={{ marginTop: 0 }}>旧账导入</Typography.Title>
      <Typography.Paragraph type="secondary">
        选择来源平台。账号授权后批量直连导入，科目、凭证与期初余额一并迁移。
      </Typography.Paragraph>
      {platforms.length === 0 ? (
        <Empty description="暂无已接入的来源平台" />
      ) : (
        <Row gutter={[12, 12]}>
          {platforms.map((p) => (
            <Col xs={24} sm={12} md={8} key={p.id}>
              <Card hoverable onClick={() => onPick(p)} styles={{ body: { padding: 18 } }}>
                <Space size={12}>
                  <Avatar shape="square" size={40} style={{ background: p.color, flex: "none" }}>
                    {p.name.slice(0, 1)}
                  </Avatar>
                  <div>
                    <div style={{ fontWeight: 600 }}>{p.name}</div>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{p.sub}</Typography.Text>
                  </div>
                </Space>
              </Card>
            </Col>
          ))}
        </Row>
      )}
    </>
  );
}
