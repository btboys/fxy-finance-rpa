# 金财代账接口文档（实测版）

> 代码实现：`fxy_bridge/platforms/jc/client.py`；滑块验证码：`captcha.py`；清洗：`mapper.py`；适配器：`adapter.py`。
> 实测账号环境：金财代账 SaaS（jcdz.jcszfw.com，代账机构「威海多有米网络科技有限公司」，351 户客户），
> 2026-12-25 抓包复刻确认。

## 0. 主机与鉴权

| 主机 | 用途 |
|---|---|
| `https://jcdz.jcszfw.com` | 全部接口（`/v1/*`）与前端 SPA |
| `https://static-jcdz.jcszfw.com` | 前端资源/CDN（客户端不需要） |

鉴权用**请求头 `token: <JWT>`**（不是 cookie）。另需带 `ttkhost: jcdz.jcszfw.com` 与浏览器 UA（网关会拦
`python-requests` 默认 UA）。token 有两级：

- 账号级 token：登录返回，用于「代账机构 → 客户列表」；
- 账套级 token：`/v1/dzgl/toBdz` 切换客户时返回，用于该客户账套内的记账接口。

响应包络 `{"result": true, "value": ..., "logId", "time"}`；`result=false` 带
`{"error": {"code","message"}}`。token 有效期约 5 天（JWT `exp`）。

## 1. 登录（账号密码 + 强制滑块拼图）

三步链：

```
1) POST /v1/edf/slideCaptcha/get   {canvasWidth: 264, canvasHeight: 127.875}
   → value: {nonceStr, canvasBase64, blockBase64, blockWidth, blockHeight, blockY}
2) 本地定位拼图块 left 像素 = slideBlockX（见下）
3) POST /v1/edf/user/login
   {
     "isReturnValue": true, "account": "",
     "password": "<md5(明文密码 + '*the3Kingdom*')>",
     "mobile": "<手机号>", "captcha": "", "remember": true,
     "clearText": "<Base64(明文密码)>", "version": "v1.0.63",
     "requestUrl": "jcdz.jcszfw.com", "loginType": "0", "channel": "pc",
     "slideNonceStr": "<nonceStr>", "slideBlockX": <left 像素>
   }
   → {"token": "<JWT>", "value": {id, mobile, nickname, token: {...orgId...}, sysOrg}}
4) POST /v1/edf/org/updateCurrentOrgDto  {"orgId": <登录返回的机构 orgId>, "internalCall": true}
   → 进入代账机构上下文（客户列表按机构查询）
```

- **滑块是强制的**：前端密码登录总是先弹拼图；`slideBlockX` 与 `slideNonceStr` 一起校验，
  位置错会返回登录失败。客户端用「拼图块轮廓落在底图缺口描边上」的梯度匹配自动求解
  （`captcha.solve_block_x`：解 PNG → 取拼图块 mask **外侧**边界像素 → 在底图梯度图上滑窗取均值最大处），
  实测两套真实样例精确命中（74 / 96），耗时约 0.1s，无需人工输入。
- `sign` 字段可不传（前端从图形验证码接口带入，实测不影响密码登录）。
- 滑块取图与登录必须同一 HTTP 会话（`nonceStr` 绑定会话）。

## 2. 代账机构 → 客户（账套）

金财是代账机构 SaaS：**一个客户 = 一个独立账套（org）**，账套 id 就是客户的 `orgId`。

```
POST /v1/yygl/khzl/getPtkhxxList
{"entity": {...全量过滤体，type: "all"...}, "page": {"currentPage": 1, "pageSize": 200}, "orders": []}
→ value.list: [{id, name, nsrsbh, orgId, vatTaxpayer, infoState, financeReportSettingDto{...}, ...}]

POST /v1/dzgl/toBdz  {"orgId": <客户 orgId>}
→ {"token": "<账套 JWT>", "value": {sysOrg: {name, accountingStandards, enabledYear, enabledMonth,
                                            vatTaxpayer, isFinanceInit, ...}}}
```

- 客户过滤体是服务端强校验的（缺字段直接 NPE/空列表），`type` 取 `self` 只返回「分配给我的」客户，
  迁移要全机构客户，取 `all`；
- `financeReportSettingDto.reportingSubCategoryName` 含准则名（如「小企业会计准则」），列表页据此预选准则；
- 纳税人类型 `vatTaxpayer`：`2000010001` 一般纳税人 / `2000010002` 小规模；
- `isFinanceInit=false` 表示该客户金财侧尚未建账，直接跳过。

## 3. 账套内接口（账套 token，基址 /v1）

```
POST /v1/cw/zb/common/queryDate            → {DisplayDate: "2026-11", EnableDate: "2019-01"}
POST /v1/gl/account/query                  → {glAccounts: [...], gradeSetting: {gradeStr: "4-3-2-2-2"}}
POST /v1/cw/kmqc/query        {"year": 2019} → 期初余额行（period 恒为 0 = 年初口径）
POST /v1/cw/pzgl/query        {"startYear","startPeriod","endYear","endPeriod","page":{...}}
                                           → {docList: [...], page: {totalPage, totalCount}}
POST /v1/cw/pz/findById       {"docId": ...} → 单张凭证全量分录
POST /v1/edf/enumDetail/batchQuery {"enumIdList": ["500001", "200002"]} → 科目类别 / 会计准则枚举
```

科目行（`glAccounts`）关键字段：

| 字段 | 含义 |
|---|---|
| `code` / `name` / `gradeName` | 科目编码 / 本级名称 / 全名（如「银行存款-招商银行」） |
| `accountTypeId` | 科目类别，走 500001 枚举（资产/负债/共同/权益/成本/损益/净资产/收入/费用/**预算收入/预算支出**） |
| `balanceDirection` | 余额方向 `0=借` `1=贷` |
| `isEndNode` | 是否末级 |
| `isCalcCustomer/Supplier/Department/Person/Project/Inventory`、`isExCalc1..10` | 辅助核算开关 |
| `isCalcQuantity` / `isCalcMulti` | 数量核算 / 外币核算开关 |

期初行（`kmqc/query`）关键字段：`accountCode/accountName/directionName`、`beginAmount`（启用期间期初）、
`yearBeginAmount`（年初）、`amountDr`/`amountCr`（本年累计）、`isEndNode`。**接口忽略 period 参数**，
恒返回 period=0 行；启用年（含年中启用）实测该值即启用期初，且辅助核算账套会同时返回
「科目汇总行 + 每条辅助维度行」（`isDetailData=true`，行上带 `customerCode/customerName` 等维度字段）。

接口有**按用户的频率限制**（实测约 1 次/秒可稳定，突发返回 `505057 接口调用频率过高`）。
逐张补拉凭证明细时客户端按 1.1s 节流，撞限流退避重试 3 次；仍失败则退回列表口径并写导入告警，不阻断整账导入。

凭证明细（`pz/findById`）的分录把数量/外币/辅助核算维度直接摊在分录上：
`quantity/price/unitName`、`currencyCode/origAmountDr|Cr`、
`customerCode|customerName` / `supplierCode|supplierName` / `departmentCode|departmentName` /
`personCode|personName` / `projectCode|projectName` / `inventoryCode|inventoryName`。
所以分录命中「数量/外币/辅助核算」科目时必须逐张拉明细，列表口径只有 `summary/accountCodeName/金额`。

> **明细接口只可信维度，不可信金额**：实测同一张数量核算凭证连续两次 `pz/findById`，金额从 2367.82 变 2465.49
> （服务端异步重算），而 `pzgl/query` 列表口径稳定且与「数量×单价」一致。客户端因此只从明细取
> 数量/单价/外币/辅助核算维度，金额一律用列表口径，按分录下标一一配对（两接口都按 rowNo 排序）。

凭证列表行（`pzgl/query`）关键字段：`docId/docType/docCode/voucherDate/creator/auditor/attachedNum/
voucherStateName`，分录 `entrys` 只有 `summary/accountCodeName/amountDr/amountCr`（**列表口径**，
不含科目编码、数量、外币、辅助核算）。需要这些维度时分录按 `pz/findById` 逐张补拉：
`entrys[]: {accountCode, accountName, accountGradeName, amountDr, amountCr, origAmountDr/Cr,
currencyCode, quantity, price, ...}`。

## 4. 客户端清洗口径

- 科目：`type` 取 500001 枚举名，`balanceDirection` 0/1 → 借/贷；辅助核算开关 → `auxiliaryAccounting`；
  数量科目带 `quantityAccounting` + `unit`（取 `unitName`），外币科目带 `currencyAccounting`（取 `currencyCode`，本地币不声明）
  （客户/供应商/部门/职员/项目/存货；`isExCalc*` 无类别名，按「自定义N」占位）；数量核算 → `quantityAccounting`；
  **预算会计类别（预算收入/预算支出/…）整类不迁移**（政府会计只迁财务会计）。
- 期初：只取末级非零行；`beginBalance=beginAmount`、`yearTotalDebit/Credit=amountDr/amountCr`、
  `yearTotal=yearBeginAmount`。
- 凭证：每分录一行中文键；字号 `docType-docCode去掉前导零`（记-6）；科目 `编码_辅助编码 全名_辅助名称`
  （辅助编码按科目声明的类别顺序拼接，与科目 VO 的 `auxiliaryAccounting` 顺序一致），无辅助维度时退化为 `编码 全名`；
  `amountDr/amountCr` 落借方/贷方金额；命中数量/外币/辅助核算科目的凭证走 `findById` 补
  `数量/单价/外币代码/币别/汇率/原币金额`（`外币代码`+`币别` 是服务端 `VoucherJdyImportVo` 的 @Alias 口径）。
  辅助核算已覆盖 客户/供应商/部门/职员/项目/存货；「自定义辅助核算（isExCalc1..10）」字段名未实测，遇到时告警。
- 期初：辅助核算科目按维度行输出 `编码_辅助编码 名称_辅助名称`（服务端按期初行的 `code_aux` 建辅助期初），
  该科目的汇总行跳过，避免同一科目重复计；维度编码缺失的维度行跳过并告警。
- 凭证查询范围：**启用期间 → 当前会计期间 + 3**（与精斗云/诺诺同口径）。
- 政府会计：剔除预算科目、逐条丢弃预算分录、跳过预算期初；整张凭证全是预算分录时跳过并在告警里列出凭证字号，
  导入结果提示「已迁移财务会计，预算会计未迁移」。

## 5. 已知限制

- 期初是**年初口径**（`kmqc/query` 忽略期间参数，恒返回 period=0 行）：实测启用年（含年中启用，如 2022-03）的
  年初余额与启用期初一致（账套启用前没有期间），因此按启用年年初余额迁移即启用期初。
- 辅助核算档案不单独建（服务端按凭证/期初里的 `编码_辅助编码` 自动建并复用）。
- 自定义辅助核算（isExCalc1..10）未映射：科目仍声明类别，但分录拿不到编码，服务端会提示缺少辅助项，需人工补。
- 导入前请自行确认目标账号下没有同名账套：客户端 `GET /account-sets` 只列当前用户可见账套，
  服务端也不拦跨用户重名，重复导入会产生同名账套；失败时也可能留下只建了科目的空账套，需在网页端删除。
- 数量/外币/辅助核算分录要逐张 `pz/findById` 补维度，受频率限制按 1.1s 节流（100 张凭证约 2 分钟）。
- 明细拉取失败**直接报错中止**（`DETAIL_UNAVAILABLE`）：这类账套缺维度会让服务端整批中断，
  宁可明确失败也不产出会导一半的载荷。
- 发票 / 日记账 / 固定资产模块未接入（金财对应模块接口未在本次账号中确认）。

## 6. 端到端导入实测（纷析云）

- 本地纷析云（financial-v5 bootJar，localhost:8012）实测三本账套全部导入成功、借贷平衡：
  - 青岛白牛（703 科目/73 期初行/1559 张凭证 6206 分录）：期初 1,036,438.67 平衡，凭证 33,010,831.13 平衡；
  - 青岛大帆国际物流（数量+外币）：数量/单价/外币代码/币别/汇率/原币金额分录，`pz/findById` 逐张补明细 47 张；
  - 橙响供应链（数量+存货辅助）：184 张凭证 872 分录、29 条数量分录、29 条辅助维度分录，借贷 25,549,327.68 平衡。
- 生产纷析云（f3.fenxi365.com）实测青岛白牛导入成功（`{"warnings": []}`），删除重复账套后仅保留业务方既有账套。

## 7. 实测数据（青岛白牛市场顾问有限公司，客户 orgId 289338472505920）

- 科目 703 个、期初行 704（末级非零 73 行，借贷各 1,036,438.67 平衡）、凭证 1559 张 / 6206 条分录
  （2019-01 启用 → 2026-10 有数，2026-11 空），借贷合计 33,010,831.13 平衡；
- 账号下 351 户客户，列表 + 单户全量拉取（含 8 页凭证）约 2 秒。
