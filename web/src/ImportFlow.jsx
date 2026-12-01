import React, { useEffect, useState } from "react";
import {
  Alert, Button, Card, Checkbox, Col, Form, Input, Modal, Row, Select, Space, Steps, Switch, Table, Tag, Typography, message,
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

// 通用导入流程：授权纷析云 → 登录来源平台 → 勾选账套批量导入。
// 平台名与登录表单字段由后端注册表（PlatformMeta）驱动。
export default function ImportFlow({ platform, onBack }) {
  const [fxy, setFxy] = useState(null);
  const [sess, setSess] = useState(null);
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
  const [keyword, setKeyword] = useState("");
  const [onlyPending, setOnlyPending] = useState(true);

  useEffect(() => {
    api.fxyMe().then((me) => {
      if (me.authorized) {
        setFxy({ user: me.user, baseUrl: me.baseUrl });
        if ((me.platforms || []).includes(platform.id)) {
          setSess({ corpName: `${platform.name}会话已建立` });
          loadAccounts();   // 免登录恢复后自动加载账套
        }
      }
    }).catch(() => {});
  }, [platform.id]);

  const setLoad = (k, v) => setLoading((s) => ({ ...s, [k]: v }));

  const onFxyLogin = async (v) => {
    setLoad("fxy", true);
    try {
      const d = await api.fxyLogin({ ...v, remember: v.remember !== false });
      localStorage.setItem("fxy.base", d.baseUrl);
      setFxy(d);
      message.success(`${BRAND}账号授权成功`);
    } catch (e) { message.error(e.message); }
    finally { setLoad("fxy", false); }
  };

  const onPlatformLogin = async (v) => {
    setLoad("platform", true);
    try {
      const d = await api.platformLogin(platform.id, { ...v, remember: v.remember !== false });
      setSess(d.corp || { corpName: `${platform.name}会话已建立` });
      message.success(`${platform.name}登录成功`);
      await loadAccounts();   // 登录成功即自动加载账套（含已导入比对）
    } catch (e) { message.error(e.message); }
    finally { setLoad("platform", false); }
  };

  // 函数声明（非 const）以便 useEffect 中提前引用
  async function loadAccounts() {
    setLoad("acct", true);
    try {
      const d = await api.accounts(platform.id);
      const list = (d.accounts && d.accounts.items) || [];
      setAccounts(list);
      setNames(Object.fromEntries(list.map((a) => [a.acctId, a.name || ""])));
      setRowStd(Object.fromEntries(list.map((a) => [a.acctId, a.standard || std])));
      setStdAuto(Object.fromEntries(list.map((a) => [a.acctId, true])));
      setStatus({});
      setProgress(null);
      // 默认勾选「尚未导入」的账套，避免重复导入
      setSelected(list.filter((a) => !a.imported).map((a) => a.acctId));
      const dup = list.filter((a) => a.imported).length;
      if (dup) message.info(`已比对${BRAND}账套：${dup} 个已导入，默认未勾选`);
    } catch (e) { message.error(e.message); }
    finally { setLoad("acct", false); }
  }

  const startBatch = async () => {
    if (!selected.length) { message.warning("请先勾选要导入的账套"); return; }
    setRunning(true);
    let done = 0, fail = 0, aborted = null;
    const picked = accounts.filter((a) => selected.includes(a.acctId));
    for (let i = 0; i < picked.length; i++) {
      const a = picked[i];
      setProgress({ cur: i + 1, total: picked.length, done, fail });
      setStatus((s) => ({ ...s, [a.acctId]: { state: "run" } }));
      try {
        await api.importOne({
          platform: platform.id,
          acctId: a.acctId, companyName: (names[a.acctId] || a.name || "").trim(),
          accountStandard: rowStd[a.acctId] || std, vatType: vat,
          standardAuto: stdAuto[a.acctId] !== false,
        }).then((d) => {
          if (d && d.standard) setRowStd((s) => ({ ...s, [a.acctId]: d.standard }));
          if (d && d.balanceWarning) message.warning(d.balanceWarning, 8);
        });
        done += 1;
        setStatus((s) => ({ ...s, [a.acctId]: { state: "ok" } }));
      } catch (e) {
        fail += 1;
        setStatus((s) => ({ ...s, [a.acctId]: { state: "fail", msg: e.message } }));
        // 会话失效：后续账套必然同样失败，立即中止并引导重新登录
        if (e.code === "SESSION_EXPIRED" || e.status === 401) {
          aborted = e;
          break;
        }
      }
    }
    setRunning(false);
    if (aborted) {
      setSess(null);
      setProgress(null);
      Modal.error({
        title: `${platform.name}登录已失效`,
        content: (
          <div>
            <p>{aborted.message}</p>
            <p style={{ color: "#888", fontSize: 12 }}>
              提示：{platform.name}为单会话策略，在网页端或其他设备登录会使客户端登录失效。
              请在上方「登录{platform.name}」重新登录后继续，已完成 {done} 个账套不受影响。
            </p>
          </div>
        ),
      });
      return;
    }
    setProgress({ cur: picked.length, total: picked.length, done, fail });
    message[fail ? "warning" : "success"](`批量导入完成：成功 ${done} · 失败 ${fail}`);
  };

  // 账套检索：匹配名称 / 账套ID，可只看未导入
  const filteredAccounts = accounts.filter((a) => {
    if (onlyPending && a.imported) return false;
    const q = keyword.trim().toLowerCase();
    if (!q) return true;
    return `${a.name || ""}${a.acctId || ""}`.toLowerCase().includes(q);
  });

  const importedCount = accounts.filter((a) => a.imported).length;

  const columns = [
    {
      title: `${platform.name}账套`, dataIndex: "name", width: 280,
      render: (v, r) => (
        <div>
          <div style={{ whiteSpace: "normal", wordBreak: "break-all" }}>
            {v}
            {r.imported && <Tag color="success" style={{ marginLeft: 6 }}>已导入</Tag>}
          </div>
          <Typography.Text type="secondary" style={{ fontSize: 11 }}>{r.acctId}</Typography.Text>
        </div>
      ),
    },
    {
      title: "比对结果", width: 130,
      render: (_, r) => (r.imported
        ? <Tag color="success" title={r.importedAs}>已导入</Tag>
        : <Tag>未导入</Tag>),
    },
    { title: "当前期间", dataIndex: "currentPeriod", width: 100 },
    {
      title: "会计准则（自动匹配，可改）", width: 230,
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
      <Typography.Title level={4}>{platform.name} · 批量导入</Typography.Title>
      <Typography.Paragraph type="secondary">
        授权{BRAND}账号 → 登录{platform.name} → 勾选账套批量导入，每个账套将在{BRAND}创建新账套并导入科目与全部期间凭证。
      </Typography.Paragraph>

      <Steps
        size="small" style={{ marginBottom: 16 }}
        current={fxy ? (sess ? 2 : 1) : 0}
        items={[{ title: `授权${BRAND}账号` }, { title: `登录${platform.name}` }, { title: "选择账套批量导入" }]}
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
            <Form.Item name="remember" valuePropName="checked" initialValue>
              <Checkbox>记住账号密码</Checkbox>
            </Form.Item>
            <Form.Item>
              <Button type="primary" htmlType="submit" loading={loading.fxy}>授权</Button>
            </Form.Item>
          </Form>
        )}
      </Card>

      <Card size="small" title={`2 · 登录${platform.name}`} style={{ marginBottom: 12 }}>
        {sess ? (
          <Space>
            <Tag color="success">已登录</Tag>
            <span>{sess.corpName}</span>
            <Button size="small" onClick={() => setSess(null)}>切换账号</Button>
          </Space>
        ) : (
          <Form layout="inline" onFinish={onPlatformLogin}>
            {(platform.loginFields || []).map((f) => (
              <Form.Item key={f.name} name={f.name} label={f.label} rules={[{ required: true, message: "必填" }]}>
                {f.type === "password"
                  ? <Input.Password style={{ width: 160 }} />
                  : <Input style={{ width: 160 }} />}
              </Form.Item>
            ))}
            <Form.Item name="remember" valuePropName="checked" initialValue>
              <Checkbox>记住账号密码</Checkbox>
            </Form.Item>
            <Form.Item>
              <Button type="primary" htmlType="submit" loading={loading.platform} disabled={!fxy}>登录</Button>
            </Form.Item>
          </Form>
        )}
      </Card>

      <Card size="small" title="3 · 选择账套批量导入">
        {/* 工具栏：上行筛选，下行导入参数与操作，避免超宽折行 */}
        <Row gutter={[12, 8]} align="middle" style={{ marginBottom: 12 }}>
          <Col flex="none">
            <Input.Search placeholder="检索账套名称或ID" allowClear style={{ width: 240 }}
                          value={keyword} onChange={(e) => setKeyword(e.target.value)} disabled={running} />
          </Col>
          <Col flex="none">
            <Space size={6}>
              <Switch checked={onlyPending} onChange={setOnlyPending} disabled={running} size="small" />
              <span style={{ whiteSpace: "nowrap" }}>仅看未导入</span>
            </Space>
          </Col>
          <Col flex="auto" style={{ textAlign: "right" }}>
            {accounts.length > 0 && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                共 {accounts.length} 个 · 已导入 {importedCount} · 显示 {filteredAccounts.length}
              </Typography.Text>
            )}
          </Col>
        </Row>

        <Row gutter={[12, 8]} align="middle" style={{ marginBottom: 12 }}>
          <Col flex="none">
            <Space size={6}>
              <span style={{ whiteSpace: "nowrap" }}>默认准则</span>
              <Select value={std} onChange={(v) => {
                      setStd(v);
                      setRowStd((s) => Object.fromEntries(Object.entries(s).map(([k, old]) => [k, stdAuto[k] === false ? old : v])));
                    }} style={{ width: 240 }} disabled={running}
                      options={STANDARDS.map(([value, label]) => ({ value, label }))} />
            </Space>
          </Col>
          <Col flex="none">
            <Space size={6}>
              <span style={{ whiteSpace: "nowrap" }}>纳税人类型</span>
              <Select value={vat} onChange={setVat} style={{ width: 140 }} disabled={running}
                      options={[{ value: "SMALL_SCALE", label: "小规模纳税人" }, { value: "COMMONLY", label: "一般纳税人" }]} />
            </Space>
          </Col>
          <Col flex="auto" style={{ textAlign: "right" }}>
            <Button onClick={loadAccounts} loading={loading.acct} disabled={!sess}>重新加载账套</Button>
          </Col>
        </Row>

        {accounts.length > 0 && (
          <>
            <Table
              size="small" rowKey="acctId" columns={columns} dataSource={filteredAccounts} pagination={false}
              scroll={{ x: 1100 }} tableLayout="fixed"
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
          <Alert
            type="info" showIcon
            message={sess ? "正在加载账套…（也可点击右上角「重新加载账套」）" : "完成上方两步后，账套列表会自动加载。"}
          />
        )}
      </Card>
    </>
  );
}