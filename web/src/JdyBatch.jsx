import React, { useEffect, useState } from "react";
import {
  Alert, Button, Card, Form, Input, Select, Space, Steps, Table, Tag, Typography, message,
} from "antd";
import { api } from "./api.js";
import { BRAND } from "./brand.js";

const STANDARDS = [
  ["SMALL_BUSINESS", "小企业会计准则"],
  ["BUSINESS", "企业会计准则"],
  ["BUSINESS20191", "企业会计准则(2019未执行新准则)"],
  ["BUSINESS20192", "企业会计准则(2019已执行新准则)"],
  ["NONGOVERNMENTAL", "民间非营利组织会计制度"],
  ["FARMER", "农民专业合作社财务会计制度"],
  ["TRADE_UNION", "工会会计制度"],
];

const STATUS_TAG = {
  wait: <Tag>等待</Tag>,
  run: <Tag color="processing">导入中…</Tag>,
  ok: <Tag color="success">成功</Tag>,
};

export default function JdyBatch({ onBack }) {
  const [fxy, setFxy] = useState(null);
  const [jdy, setJdy] = useState(null);
  const [accounts, setAccounts] = useState([]);
  const [names, setNames] = useState({});
  const [rowStd, setRowStd] = useState({});
  const [stdAuto, setStdAuto] = useState({});
  const [status, setStatus] = useState({});
  const [selected, setSelected] = useState([]);
  const [std, setStd] = useState("SMALL_BUSINESS");
  const [vat, setVat] = useState("SMALL_SCALE");
  const [loading, setLoading] = useState({});
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState(null);

  useEffect(() => {
    api.fxyMe().then((me) => {
      if (me.authorized) {
        setFxy({ user: me.user, baseUrl: me.baseUrl });
        if (me.jdy) setJdy({ corpName: "精斗云会话已建立" });
      }
    }).catch(() => {});
  }, []);

  const setLoad = (k, v) => setLoading((s) => ({ ...s, [k]: v }));

  const onFxyLogin = async (v) => {
    setLoad("fxy", true);
    try {
      const d = await api.fxyLogin(v);
      localStorage.setItem("fxy.base", d.baseUrl);
      setFxy(d);
      message.success(`${BRAND}账号授权成功`);
    } catch (e) { message.error(e.message); }
    finally { setLoad("fxy", false); }
  };

  const onJdyLogin = async (v) => {
    setLoad("jdy", true);
    try {
      const d = await api.jdyLogin(v);
      setJdy(d.corp || { corpName: "精斗云会话已建立" });
      message.success("精斗云登录成功");
    } catch (e) { message.error(e.message); }
    finally { setLoad("jdy", false); }
  };

  const loadAccounts = async () => {
    setLoad("acct", true);
    try {
      const d = await api.accounts();
      const list = d.accounts || [];
      setAccounts(list);
      setNames(Object.fromEntries(list.map((a) => [a.acctId, a.name || ""])));
      setRowStd(Object.fromEntries(list.map((a) => [a.acctId, a.standard || std])));
      setStdAuto(Object.fromEntries(list.map((a) => [a.acctId, true])));
      setStatus({});
      setProgress(null);
    } catch (e) { message.error(e.message); }
    finally { setLoad("acct", false); }
  };

  const startBatch = async () => {
    if (!selected.length) { message.warning("请先勾选要导入的账套"); return; }
    setRunning(true);
    let done = 0, fail = 0;
    const picked = accounts.filter((a) => selected.includes(a.acctId));
    for (let i = 0; i < picked.length; i++) {
      const a = picked[i];
      setProgress({ cur: i + 1, total: picked.length, done, fail });
      setStatus((s) => ({ ...s, [a.acctId]: { state: "run" } }));
      try {
        await api.importOne({
          acctId: a.acctId, companyName: (names[a.acctId] || a.name || "").trim(),
          accountStandard: rowStd[a.acctId] || std, vatType: vat,
          standardAuto: stdAuto[a.acctId] !== false,
        }).then((d) => {
          if (d && d.standard) setRowStd((s) => ({ ...s, [a.acctId]: d.standard }));
        });
        done += 1;
        setStatus((s) => ({ ...s, [a.acctId]: { state: "ok" } }));
      } catch (e) {
        fail += 1;
        setStatus((s) => ({ ...s, [a.acctId]: { state: "fail", msg: e.message } }));
      }
    }
    setProgress({ cur: picked.length, total: picked.length, done, fail });
    setRunning(false);
    message[fail ? "warning" : "success"](`批量导入完成：成功 ${done} · 失败 ${fail}`);
  };

  const columns = [
    {
      title: "精斗云账套", dataIndex: "name",
      render: (v, r) => <>{v} <Typography.Text type="secondary" style={{ fontSize: 11 }}>{r.acctId}</Typography.Text></>,
    },
    { title: "当前期间", dataIndex: "currentPeriod", width: 90 },
    {
      title: "会计准则（自动匹配，可改）", width: 210,
      render: (_, r) => (
        <Select size="small" value={rowStd[r.acctId] || std} disabled={running} style={{ width: "100%" }}
                options={STANDARDS.map(([value, label]) => ({ value, label }))}
                onChange={(v) => {
                  setRowStd((s) => ({ ...s, [r.acctId]: v }));
                  setStdAuto((s) => ({ ...s, [r.acctId]: false }));
                }} />
      ),
    },
    {
      title: "新账套单位名称（可改）", width: 260,
      render: (_, r) => (
        <Input size="small" value={names[r.acctId]} disabled={running}
               onChange={(e) => setNames((s) => ({ ...s, [r.acctId]: e.target.value }))} />
      ),
    },
    {
      title: "状态", width: 150,
      render: (_, r) => {
        const st = status[r.acctId];
        if (!st) return STATUS_TAG.wait;
        if (st.state === "fail") return <Tag color="error" title={st.msg}>失败</Tag>;
        return STATUS_TAG[st.state];
      },
    },
  ];

  return (
    <>
      <Typography.Link onClick={onBack}>← 返回平台选择</Typography.Link>
      <Typography.Title level={4}>金蝶精斗云 · 批量导入</Typography.Title>
      <Typography.Paragraph type="secondary">
        精斗云是旧账来源之一。授权{BRAND}账号 → 登录精斗云 → 勾选账套批量导入，每个账套将在{BRAND}创建新账套并导入科目与全部期间凭证。
      </Typography.Paragraph>

      <Steps
        size="small" style={{ marginBottom: 16 }}
        current={fxy ? (jdy ? 2 : 1) : 0}
        items={[{ title: `授权${BRAND}账号` }, { title: "登录精斗云" }, { title: "选择账套批量导入" }]}
      />

      <Card size="small" title={`1 · 授权${BRAND}账号`} style={{ marginBottom: 12 }}>
        {fxy ? (
          <Space>
            <Tag color="success">已授权</Tag>
            <span>{fxy.user} @ {fxy.baseUrl}</span>
            <Button size="small" onClick={() => setFxy(null)}>重新授权</Button>
          </Space>
        ) : (
          <Form layout="inline" onFinish={onFxyLogin}
                initialValues={{ baseUrl: localStorage.getItem("fxy.base") || import.meta.env.VITE_FXY_BASE_URL }}>
            <Form.Item name="baseUrl" label="服务器地址" rules={[{ required: true, message: "必填" }, { pattern: /^https?:\/\//, message: "需以 http(s):// 开头" }]}>
              <Input placeholder={import.meta.env.VITE_FXY_BASE_URL} style={{ width: 240 }} />
            </Form.Item>
            <Form.Item name="mobile" label="账号" rules={[{ required: true, message: "必填" }]}>
              <Input placeholder="手机号" style={{ width: 140 }} />
            </Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true, message: "必填" }]}>
              <Input.Password style={{ width: 140 }} />
            </Form.Item>
            <Form.Item>
              <Button type="primary" htmlType="submit" loading={loading.fxy}>授权</Button>
            </Form.Item>
          </Form>
        )}
      </Card>

      <Card size="small" title="2 · 登录精斗云" style={{ marginBottom: 12 }}>
        {jdy ? (
          <Space>
            <Tag color="success">已登录</Tag>
            <span>{jdy.corpName}</span>
            <Button size="small" onClick={() => setJdy(null)}>切换账号</Button>
          </Space>
        ) : (
          <Form layout="inline" onFinish={onJdyLogin}>
            <Form.Item name="account" label="精斗云账号" rules={[{ required: true, message: "必填" }]}>
              <Input style={{ width: 160 }} />
            </Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true, message: "必填" }]}>
              <Input.Password style={{ width: 160 }} />
            </Form.Item>
            <Form.Item>
              <Button type="primary" htmlType="submit" loading={loading.jdy} disabled={!fxy}>登录</Button>
            </Form.Item>
          </Form>
        )}
      </Card>

      <Card size="small" title="3 · 选择账套批量导入">
        <Space wrap style={{ marginBottom: 12 }}>
          <span>默认准则（未识别时）</span>
          <Select value={std} onChange={(v) => {
                  setStd(v);
                  setRowStd((s) => Object.fromEntries(Object.entries(s).map(([k, old]) => [k, stdAuto[k] === false ? old : v])));
                }} style={{ width: 260 }} disabled={running}
                  options={STANDARDS.map(([value, label]) => ({ value, label }))} />
          <span>纳税人类型</span>
          <Select value={vat} onChange={setVat} style={{ width: 140 }} disabled={running}
                  options={[{ value: "SMALL_SCALE", label: "小规模纳税人" }, { value: "COMMONLY", label: "一般纳税人" }]} />
          <Button onClick={loadAccounts} loading={loading.acct} disabled={!jdy}>加载账套</Button>
        </Space>

        {accounts.length > 0 && (
          <>
            <Table
              size="small" rowKey="acctId" columns={columns} dataSource={accounts} pagination={false}
              rowSelection={{
                selectedRowKeys: selected, onChange: setSelected,
                getCheckboxProps: () => ({ disabled: running }),
              }}
            />
            <Space style={{ marginTop: 12 }}>
              <Button type="primary" onClick={startBatch} loading={running}>开始批量导入</Button>
              {progress && (
                <Typography.Text type="secondary">
                  {progress.cur} / {progress.total} · 成功 {progress.done} · 失败 {progress.fail}
                </Typography.Text>
              )}
            </Space>
          </>
        )}
        {accounts.length === 0 && (
          <Alert type="info" showIcon message="完成上方两步后点击「加载账套」。" />
        )}
      </Card>
    </>
  );
}