# 柠檬云接口文档（实测版）

> 代码实现：`fxy_bridge/platforms/nmy/client.py`；清洗：`fxy_bridge/platforms/nmy/mapper.py`；适配器：`fxy_bridge/platforms/nmy/adapter.py`。
> 实测账号环境：柠檬云免费版（acc），2026-12-01 抓包复刻确认。

## 0. 主机与鉴权

| 主机 | 用途 |
|---|---|
| `https://auth.ningmengyun.com/v2` | OAuth2 授权（登录/续期） |
| `https://japigr.ningmengyun.com` | 免费版记账业务 API（本文档全部 `/api/*`） |
| `https://j6.ningmengyun.com` | 免费版记账前端（Origin/Referer） |
| `https://jm2.ningmengyun.com` | 登录站（网页登录页，client 常量来源） |

鉴权三件套（缺一不可，实测 403 排查确认）：

1. `Authorization: Bearer <access_token>` 请求头
2. `appasid: <appAsId>` 请求头 **与** 同名查询参数（账套级接口；值来自 SwitchV2）
3. `access_token=<token>` 查询参数

响应包络：`{state: 1000, subState, data, msg}`；`state != 1000` 为业务错误（9999 通用错误）。
`401/403 {"Message":""}` 为鉴权失败（token 失效或缺 appasid）。

## 1. 登录（OAuth2 密码模式）

```
POST https://auth.ningmengyun.com/v2/oauth/token
Content-Type: application/x-www-form-urlencoded

grant_type=password&client_id=123456&client_secret=abcdef&username=<手机号>&password=<明文密码>
→ {access_token, refresh_token, expires_in: 86399, token_type: "bearer"}
```

- `client_id=123456` / `client_secret=abcdef` 为网页登录页公开常量（jm2 `js/app.*.js` goLogin）。
- 密码明文表单提交，无加密。
- 续期：`PUT` 同一端点，`grant_type=refresh_token&client_id&client_secret&refresh_token=<rt>`（实测可用）。
- 会话约 24h；客户端落盘 `nmy-token.json`（权限 600，只存 token 不存密码），启动自动恢复，过期自动 refresh。

## 2. 账套

```
GET /api/AccountSetOnlyAuth/TopInfoV2          （无需 appasid）
→ data.accountList: [{asid, appAsId, asname, accountStandard, asStartYear, asStartMonth,
                      locked, needLockPassword, isCurrentUserAdmin, isFreeValid, isColdas}]

POST /api/AccountSetOnlyAuth/SwitchV2?asid=<asid>
→ data: {status: 200, appAsid: "<asid>I41l60"}   后续账套级接口带此 appasid

GET /api/AccountSet/Info                        账套信息
→ data: {accountingStandard, subAccountingStandard, asubLength: "4222"(编码规则), taxpayerName, ...}

POST /api/User/UserInfo                         （无需 appasid）
→ data.data: {userSn, userId, userName, nickName, mobile}
```

准则枚举（accountStandard / accountingStandard）：
1 小企业会计准则 · 2 企业会计准则（subAccountingStandard：1=2019未执行新准则 2=2019已执行）·
3 民间非营利(2004) · 9 民间非营利(2026) · 4 农民专业合作社 · 5 农民专业合作社(2023) ·
6 工会 · 7 农村集体经济组织。

## 3. 期间

```
POST /api/Checkout/GetPeriodList
→ data: [{pid, asid, year, sn, startDate, endDate, status, isActive}]   升序
```

凭证查询的期间参数是 **pid**（不是年月）。全量导入取首尾 pid。

## 4. 科目

```
GET /api/AccountSubject/List?showDisabled=true
→ data: [{asubId, parentId, asubCode, asubName, asubAAName, asubType, direction, status,
          assistingAccounting, aatypeNames, aatypes, quantityAccounting,
          foreigncurrency, fcAdjust, fcIds, fcItems, asubLevel}]
```

- `asubType`：1资产 2负债 3共同 4权益 5成本 6损益 7净资产 8收入 9支出 10拨付
- `direction`：1借 2贷
- `aatypeNames`：辅助核算类别名（多个时逗号分隔，清洗归一为 `/` 分割）
- `fcItems`：外币列表（fcCode），RMB 本位币不映射

## 5. 凭证

```
GET /api/Voucher/PagingList?startPid=<pid>&endPid=<pid>&pageIndex=1&pageSize=50
    &sortColumn=V_DATE&approvalStatus=0
→ data: {data: [凭证], count: 总数}

凭证: {pid, vid, vgName: "记", vnum: 1, vdate: "2019/10/13 0:00:00", preparedBy, approvedBy,
       approveStatus, attachments, note, voucherLines: [分录]}
分录: {asubId, asubCode, asubName: "560302 财务费用-手续费", asubAAName(无辅助后缀),
       description: "短信费", debit: 2.0, credit: 0.0, aacode(辅助档案aaeId), assistingAccounting,
       fcCode, fcAmount, quantity, price}
```

**期间参数实测**：正确参数为 `startPid/endPid`（期间 pid）；`periodStart/periodEnd` 等名称被忽略，
**不传期间参数默认只返回当前期间**。期间列表（GetPeriodList）可能滞后于凭证（实测某账套列表止于
2019-10 但凭证延伸至后续期间），故查询范围取**启用期间 → 当前月份+3**：
`endPid = 首期间pid + 启用至当前+3的月数`（pid 按期间顺序递增），与列表末 pid 取大。
`approvalStatus=0` 为全部（含未审核）。翻页至累计行数 ≥ count。

**辅助核算**：分录 `aacode` 即辅助档案 `aaeId`（可多个，_ 分割），档案接口
`/api/AssistingAccounting/Paging{Customer|Vendor|Employee|Department|Project|Stock|Custom}List`
返回 `aaNum/aaName/aaeId`。服务端要求科目字段为 `code_auxCode name_auxName` 形态
（辅助编码在编码侧），清洗按档案重建；辅助项顺序与科目 aatypeNames 类别顺序一致。

## 5.1 期初余额

```
GET /api/InitialBalance/List?type=0&searchInfo=
→ data: {items: [科目余额行], isJanuary, ...}

行: {asubCode, asubName, direction, isLeafNode, initial(期初本位币), initialQut(数量),
     initialFC(原币), debit(本年累计借方), credit(本年累计贷方), forency(币别), total, ...}
```

type：0 全部 / 1 资产 / 2 负债 / 4 权益 / 5 成本 / 6 损益。
清洗只取末级（isLeafNode）且非零行；父级余额由服务端汇总。

## 6. 清洗映射（-> /sync/jdy/push 口径）

| 导入字段 | 柠檬云来源 |
|---|---|
| subjects.code / name | asubCode / asubName |
| subjects.type | asubType → JDY 类别词汇（1→流动资产 2→流动负债 4→所有者权益 5→成本 6→损益） |
| subjects.balanceDirection | direction → 借/贷 |
| subjects.auxiliaryAccounting | aatypeNames 归一 `/` 分割 |
| subjects.currencyAccounting | fcItems.fcCode `/` 分割（除 RMB） |
| subjects.adjustments | fcAdjust → "是" |
| vouchers.voucherNumber | vgName-vnum（记-1） |
| vouchers.date | vdate 日期部分（/ → -） |
| vouchers.digest / subjectTitle | 分录 description / asubName |
| vouchers.makingPeople / auditor | preparedBy / approvedBy |
| vouchers.debitAmount / creditAmount | 分录 debit / credit（每分录一行） |
| balances.beginBalance / yearTotalDebit / yearTotalCredit | 期初行 initial / debit / credit（末级非零行） |
| accountStandard | 账套 accountingStandard + subAccountingStandard 映射（自动匹配优先） |

凭证键名为服务端 `VoucherJdyImportVo` 的 @Alias 中文口径（凭证字号/日期/摘要/科目/制单人/审核人/借方金额/贷方金额）；
科目与期初 VO 无 @Alias，用英文字段名。

**凭证字号归一**：服务端 `getWord()/getCode()` 固定按 `-` 拆分（`word-number`）并对编号 `parseInt`，
而柠檬云凭证字允许自带分隔符（实测某账套有 `记-果汁`、`记-肉铺` 两个自定义凭证字），直接拼成
`记-果汁-1` 会让服务端把「果汁」当编号抛 `NumberFormatException`。清洗时折叠凭证字内的分隔符
（`记-果汁` → `记果汁`，保留两个字的区分避免同日期合并且编号冲突），编号非数字/重复时按同字同日期顺序补号。

## 7. 已知限制

1. 服务端 `/sync/jdy/push` 的类别归一（`SyncJdyService.jdyType`）按精斗云词汇设计：
   共同/净资产/收入/支出等非小企业准则类别会被归入「损益」。小企业准则账套（绝大多数）完全正确；
   其他准则账套导入后需核对科目类别。
2. 账套列表接口不含当前期间，导入流程「当前期间」列留空（进入账套拉取时以期间列表首尾为准）。
3. `locked=true` 的账套需锁定密码，SwitchV2 会失败并透传错误。
4. 农村集体经济组织准则（7）无对应纷析云枚举，回退用户选择的默认准则。
5. 代账版（jaaapigr）与专业版（jproapigr）主机不同，本适配器仅覆盖免费版（japigr）；
   测试账号为免费版用户。