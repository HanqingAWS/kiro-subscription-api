# Kiro 账号自动开通 API 设计文档（kiro-subscription-api）

> Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.

| 项目 | 内容 |
|---|---|
| 版本 | v1.1（2026-11-28）：认证改为 API Key + 来源 IP 白名单（可选 SigV4）；项目更名为 kiro-subscription-api |
| 适用场景 | 飞书审批通过后自动开通 Kiro 账号；员工离职或不再使用时自动回收 |
| 交付物 | CDK 工程 `kiro-subscription-api`（API Gateway + Lambda），部署到客户指定的 VPC 和子网 |
| 测试结论 | 已在测试环境部署，端到端测试全部通过（安全门禁、5 种方案开通、重复申请、查询、删除与防误删、限流、审计）。Kiro 侧生效时间不固定，见第 5 节。详见《测试报告》 |

## 1. 结论先行

1. **Kiro 的订阅和 Credit Sharing 分配目前没有公开 API**，在 Kiro 控制台里才能操作。本方案用 **IAM Identity Center 组映射** 实现自动化：
    - 管理员在 Kiro 控制台做一次性配置：每个方案（Pro / Pro+ / Pro Max / Power / Credit Sharing）各绑定一个 Identity Center 组。
    - 之后开通和回收都只调用 **公开的 Identity Center（identitystore）API**，做两件事：创建或删除用户，加入或移出组。
    - 这是 Kiro 文档支持的做法：用户加入已绑定的组即获得对应方案，移出组即取消。
2. **不依赖任何未公开接口**。Lambda 权限只限一个 Identity Store 的用户和组操作，不受 AWS 控制台内部接口变化影响。
3. **新员工设置密码** 使用 Identity Center 内置的“邮件验证码（Email OTP）”。开通接口返回门户地址、用户名和登录指引，由飞书通知员工。员工首次登录时，AWS 自动发验证码邮件，员工随后设置密码。
4. **接口安全**：公网 REST API，按客户要求使用 **API Key + 来源 IP 白名单**：
    - 资源策略只允许白名单 IP，其他来源一律显式拒绝，即使带了正确的 API Key 也不行；
    - 每个请求都要带请求头 `x-api-key`，并且有限流和每日配额；
    - 调用很简单，curl 加一个请求头就行。需要更强的认证时，可以打开 `requireSigV4` 开关，再叠加 IAM 签名。

    没有任何 `0.0.0.0/0` 入站规则，Lambda 也不开放入站端口。

5. **友好的错误提示**：所有错误（包括网关层的认证失败、限流）都按统一 JSON 返回，带中文提示。例如邮箱重复时返回 409 `EMAIL_ALREADY_EXISTS`，并告知该员工当前已开通的方案。
6. **生效时间不固定**：开通和删除接口约 1 秒返回。员工加入方案组后，Kiro 侧出现订阅的时间在测试中差别很大：第一次约 **20 秒**，第二次（多个组同时绑定后）**30 分钟以上**仍未出现。Kiro 文档说明最长可能需要 **24 小时**。删除方向是异步的：Identity Center 账号立即删除，Kiro 控制台里的记录先显示 Pending，次日变为 CANCELLED（不计费）。详见第 5 节。

## 2. 背景与范围

**背景**：客户用飞书管理员工身份（SSO），Kiro 用户量大。员工申请 Kiro 走飞书审批，审批通过后，目前要由管理员在 AWS 控制台手工开通，效率低、易出错。

**本方案负责**

- 开通接口：创建 Identity Center 用户，并按参数加入订阅档位组或 Credit Sharing 组。
- 查询接口：查询员工是否已开通及当前方案，可用于飞书提单前查重。
- 删除接口：先取消 Kiro 方案（移出方案组），再删除 Identity Center 用户。
- 部署：CDK 一键部署，使用客户指定的已有 VPC 和子网，不新建 VPC。

**不在范围内**

- 飞书审批表单、流程和界面（客户已有）。
- 方案切换和升降档。订阅迁到 Credit Sharing 后不可逆，误操作代价大，所以不提供接口，由管理员在控制台处理。
- Kiro 用量上限、加购 credits、Overage 设置（在 Kiro 控制台或 Service Quotas 中配置）。

## 3. 总体架构

<div class="figure">
<svg viewBox="0 0 980 430" xmlns="http://www.w3.org/2000/svg" font-family="-apple-system,Segoe UI,PingFang SC,Microsoft YaHei,sans-serif" font-size="13">
  <defs>
    <marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#475569"/></marker>
  </defs>
  <rect x="10" y="20" width="200" height="380" rx="10" fill="#f1f5f9" stroke="#cbd5e1"/>
  <text x="110" y="44" text-anchor="middle" font-weight="600" fill="#0f172a">客户侧</text>
  <rect x="30" y="64" width="160" height="58" rx="8" fill="#fff" stroke="#3b82f6"/>
  <text x="110" y="88" text-anchor="middle" fill="#1e3a8a" font-weight="600">飞书审批 / 离职流程</text>
  <text x="110" y="108" text-anchor="middle" fill="#475569" font-size="12">员工申请 → 审批通过</text>
  <rect x="30" y="170" width="160" height="78" rx="8" fill="#fff" stroke="#3b82f6"/>
  <text x="110" y="194" text-anchor="middle" fill="#1e3a8a" font-weight="600">客户集成后端</text>
  <text x="110" y="214" text-anchor="middle" fill="#475569" font-size="12">公网 / 机房，出口 IP 固定</text>
  <text x="110" y="232" text-anchor="middle" fill="#475569" font-size="12">请求头 x-api-key</text>
  <rect x="30" y="300" width="160" height="70" rx="8" fill="#fff" stroke="#3b82f6"/>
  <text x="110" y="324" text-anchor="middle" fill="#1e3a8a" font-weight="600">员工</text>
  <text x="110" y="344" text-anchor="middle" fill="#475569" font-size="12">收到飞书通知 → 门户登录</text>
  <text x="110" y="360" text-anchor="middle" fill="#475569" font-size="12">邮件验证码 → 设密码</text>
  <line x1="110" y1="122" x2="110" y2="168" stroke="#475569" marker-end="url(#ar)"/>

  <rect x="250" y="20" width="720" height="380" rx="10" fill="#fff7ed" stroke="#fdba74"/>
  <text x="610" y="44" text-anchor="middle" font-weight="600" fill="#7c2d12">客户 AWS 账号（本方案部署内容）</text>
  <rect x="270" y="64" width="250" height="196" rx="8" fill="#fff" stroke="#f97316"/>
  <text x="395" y="88" text-anchor="middle" font-weight="600" fill="#9a3412">API Gateway（REST，Regional）</text>
  <rect x="285" y="102" width="220" height="30" rx="5" fill="#fef3c7"/><text x="395" y="122" text-anchor="middle" fill="#78350f">第 1 道　资源策略：来源 IP 白名单</text>
  <rect x="285" y="140" width="220" height="30" rx="5" fill="#fef3c7"/><text x="395" y="160" text-anchor="middle" fill="#78350f">第 2 道　API Key（x-api-key）</text>
  <rect x="285" y="178" width="220" height="30" rx="5" fill="#fef3c7"/><text x="395" y="198" text-anchor="middle" fill="#78350f">第 3 道　限流 / 每日配额（用量计划）</text>
  <text x="395" y="238" text-anchor="middle" fill="#475569" font-size="12">可选：requireSigV4 再叠加 IAM 签名</text>
  <line x1="190" y1="209" x2="268" y2="160" stroke="#475569" marker-end="url(#ar)"/>
  <text x="228" y="172" text-anchor="middle" fill="#475569" font-size="11">HTTPS</text>

  <rect x="545" y="64" width="220" height="196" rx="8" fill="#eef2ff" stroke="#6366f1" stroke-dasharray="5 3"/>
  <text x="655" y="86" text-anchor="middle" font-weight="600" fill="#3730a3">客户已有 VPC / 私有子网</text>
  <rect x="560" y="100" width="190" height="78" rx="8" fill="#fff" stroke="#6366f1"/>
  <text x="655" y="130" text-anchor="middle" font-weight="600" fill="#312e81">Lambda（Python）</text>
  <text x="655" y="148" text-anchor="middle" fill="#475569" font-size="12">校验 / 查重 / 回滚 / 防误删</text>
  <text x="655" y="166" text-anchor="middle" fill="#475569" font-size="11.5">安全组：无入站，仅出站 443</text>
  <rect x="560" y="194" width="190" height="50" rx="8" fill="#fff" stroke="#94a3b8"/>
  <text x="655" y="215" text-anchor="middle" fill="#334155">NAT 或 VPC Endpoint</text>
  <text x="655" y="233" text-anchor="middle" fill="#64748b" font-size="11">访问 identitystore</text>
  <line x1="520" y1="150" x2="558" y2="140" stroke="#475569" marker-end="url(#ar)"/>
  <line x1="655" y1="178" x2="655" y2="192" stroke="#475569" marker-end="url(#ar)"/>

  <rect x="790" y="64" width="160" height="110" rx="8" fill="#fff" stroke="#10b981"/>
  <text x="870" y="88" text-anchor="middle" font-weight="600" fill="#065f46">IAM Identity Center</text>
  <text x="870" y="110" text-anchor="middle" fill="#475569" font-size="12">用户（邮箱唯一）</text>
  <text x="870" y="128" text-anchor="middle" fill="#475569" font-size="12">方案组 kiro-pro …</text>
  <text x="870" y="146" text-anchor="middle" fill="#475569" font-size="12">kiro-credit-sharing</text>
  <text x="870" y="164" text-anchor="middle" fill="#475569" font-size="12">Email OTP 设置密码</text>
  <line x1="750" y1="214" x2="830" y2="176" stroke="#475569" marker-end="url(#ar)"/>
  <text x="768" y="190" fill="#475569" font-size="11">公开 API</text>

  <rect x="790" y="210" width="160" height="88" rx="8" fill="#fff" stroke="#8b5cf6"/>
  <text x="870" y="234" text-anchor="middle" font-weight="600" fill="#5b21b6">Kiro</text>
  <text x="870" y="254" text-anchor="middle" fill="#475569" font-size="12">控制台一次性绑定：</text>
  <text x="870" y="272" text-anchor="middle" fill="#475569" font-size="12">组 → 订阅档位 / 共享池</text>
  <line x1="870" y1="174" x2="870" y2="208" stroke="#8b5cf6" stroke-dasharray="4 3" marker-end="url(#ar)"/>

  <rect x="560" y="300" width="390" height="80" rx="8" fill="#fff" stroke="#94a3b8"/>
  <text x="755" y="324" text-anchor="middle" font-weight="600" fill="#334155">CloudWatch Logs</text>
  <text x="755" y="344" text-anchor="middle" fill="#475569" font-size="12">结构化审计日志：谁 / 何时 / 来源 IP / 邮箱 / userId / 方案 / 审批单号</text>
  <text x="755" y="362" text-anchor="middle" fill="#475569" font-size="12">（可选）API 访问日志</text>
  <line x1="655" y1="260" x2="655" y2="298" stroke="#475569" marker-end="url(#ar)"/>
  <path d="M790,150 C 772,190 772,282 720,282 L 250,282 C 215,282 205,325 192,332" fill="none" stroke="#10b981" stroke-dasharray="5 4" marker-end="url(#ar)"/>
  <text x="400" y="275" text-anchor="middle" fill="#065f46" font-size="11">员工首次登录：AWS 发送邮件验证码</text>
</svg>
<div class="caption">图 1 总体架构。实线为接口调用链路，虚线为 Kiro 绑定关系和员工登录。</div>
</div>

| 组件 | 说明 |
|---|---|
| API Gateway | REST API（Regional 公网端点），Stage `v1`，路径 `/users`。门禁：来源 IP 白名单 + API Key + 限流（可选再加 SigV4）。网关错误统一返回中文 JSON。 |
| Lambda | Python 3.14（arm64），256 MB，超时 25 秒，部署在客户指定的私有子网。只调用 identitystore。 |
| IAM Identity Center | 用户和方案组所在位置，可以与 API 在不同区域（例如 IdC 在 us-east-1，API 在其他区域）。 |
| Kiro | 管理员在 Kiro 控制台把方案组绑定到订阅档位或 Credit Sharing（一次性）。 |
| CloudWatch Logs | Lambda 输出结构化审计日志，默认保留 365 天。可选开启 API 访问日志。 |

本方案不使用数据库。组映射写在部署配置文件里；审计信息写入 CloudWatch Logs，同时由开通接口返回 `userId`，供飞书工单保存。

## 4. 方案映射与计费要点

| 方案（接口参数） | Identity Center 组（示例） | Kiro 控制台绑定位置 | 价格 / 额度 | 加入与移出时的计费 |
|---|---|---|---|---|
| `mode=SUBSCRIPTION, tier=PRO` | `kiro-pro` | Subscriptions → Add group → Pro | $20/人/月，1,000 credits | 月中订阅：按剩余天数折算，当月即可拿到该档位全部 credits；月中取消：当月按全月收费，下月 1 日停止 |
| `tier=PRO_PLUS` | `kiro-pro-plus` | 同上 → Pro+ | $40/人/月，2,000 credits | 同上 |
| `tier=PRO_MAX` | `kiro-pro-max` | 同上 → Pro Max | $100/人/月，5,000 credits | 同上 |
| `tier=POWER` | `kiro-power` | 同上 → Power | $200/人/月，10,000 credits | 同上 |
| `mode=CREDIT_SHARING` | `kiro-credit-sharing` | Credit Sharing → Kiro Access Groups | 每席位 $20/月，向共享池加 500 credits（最少 2 席位） | 月中加入按剩余天数折算；没有 overage，用完即阻断。预付（Prepaid）模式下席位要单独购买或移除 |

说明：

- 价格以 Kiro 官方定价为准。同一人在多个订阅组里只按最高档收费；在多个共享组里只算一个席位。
- 组名可以自定义，配置文件里不写的方案视为“未启用”，接口会返回 `PLAN_NOT_ENABLED`。
- **订阅迁到 Credit Sharing 后不能直接切回**，所以本接口不提供方案切换。开通接口只对新用户生效；员工已存在时返回 `EMAIL_ALREADY_EXISTS`，并告知当前方案。

## 5. 实测数据（测试环境）

测试环境：API 和 Lambda 在 us-east-1，Identity Center 在 us-west-2（跨区域），Kiro profile 在 us-east-1。数据来自 2026-11-27 的端到端测试和 Kiro 侧观测，详见《测试报告》。

### 5.1 生效时间

| 环节 | 实测结果 | 说明 |
|---|---|---|
| 调用开通接口 → 返回成功 | **约 1 秒**（中位数 962 ms；冷启动后的首个请求约 2–3 秒） | 返回时 Identity Center 用户已创建并加入方案组，员工可以马上去门户设置密码 |
| 加入方案组 → Kiro 侧出现订阅 | **不固定：约 20 秒 ～ 30 分钟以上**。第一次（单个组刚绑定）约 20 秒；第二次（4 个订阅组和 1 个共享组同时绑定后）30 分钟以上仍未出现 | 出现时状态为 Pending（来源 GROUP），员工首次登录 Kiro 后变为 Active，从这时开始计费。Kiro 文档写的是“最长 24 小时” |
| 调用删除接口 → 返回成功 | **约 1 秒** | 返回时用户已移出方案组，Identity Center 用户已删除，员工无法再登录门户 |
| 删除 → Kiro 控制台记录更新 | 观测的 **45 分钟内仍显示 Pending**；**次日已变为 CANCELLED** | Kiro 侧是异步处理，Pending 不计费。订阅用户月中取消，当月按全月计费，下月 1 日停止 |
| 修改 IP 白名单 → 生效 | 重新部署后**约 1 分钟** | CDK 会自动重新部署 Stage |

**使用建议**

- 飞书通知建议写：“账号已开通，Kiro 权限可能需要一段时间生效（最长 24 小时）”。超过 24 小时仍提示没有订阅时，再请管理员检查方案组是否已在 Kiro 控制台绑定；绑定无误时联系 AWS Support。
- 离职处理以接口返回为准：返回 200 就表示账号已删除，员工无法再登录。Kiro 控制台里的记录可能延后更新，不影响结果。
- Credit Sharing 如果是预付席位：按 Kiro 文档，员工第一次使用 Kiro 时才占用席位，席位不足时会处于“等待席位”状态（测试环境未实测，见 5.3）。

### 5.2 其他实测结论

| 项目 | 实测结果 | 对客户部署的影响 |
|---|---|---|
| 邮箱大小写 | Identity Center 按邮箱、用户名查询都不区分大小写，唯一性校验也不区分大小写 | 大小写混合的存量账号也能正确查重、查询和删除 |
| 出口 IP | 同一台服务器访问不同目的地可能走不同的出口 IP（测试机访问 API Gateway 时的出口，和 checkip 显示的不一样） | 白名单要按 API 访问日志或拒绝信息里的真实来源 IP 配置，上线前核对一次 |
| 安全门禁 | 不带 API Key、API Key 错误、非白名单 IP（即使 API Key 正确）全部被拒绝，并返回中文 JSON；拒绝时会带出调用方的来源 IP | 白名单内用 curl 加一个请求头 `x-api-key` 就能调用；白名单要写客户后端的真实出口 IP |
| 限流 | API Gateway 限流是尽力而为：短时突发可能先被放行，随后稳定返回 429 | 限流用于防刷，飞书侧遇到 429 时退避重试即可 |
| 跨区域 | API 和 Identity Center 不在同一区域时也能正常工作（经 NAT 访问） | `idcRegion` 可以与部署区域不同；同区域部署时延迟更低 |

### 5.3 测试环境未覆盖的项

| 项目 | 原因 | 建议验收方式 |
|---|---|---|
| 员工首次登录：邮件验证码 → 设置密码 → 登录 Kiro | 需要真实邮箱和人工操作 | 用 1 个真实员工走一遍完整流程 |
| Credit Sharing 组在 Kiro 侧的效果（席位、等待席位） | 测试账号的共享组还没在 Kiro 侧绑定 | 绑定后开通 1 个员工，在 Kiro 控制台的 Pooled Users 中核对 |

## 6. 接口规范

### 6.1 通用约定

| 项目 | 约定 |
|---|---|
| 地址 | `https://{apiId}.execute-api.{region}.amazonaws.com/v1/users`（部署输出 `UsersEndpoint`） |
| 认证 | 默认用 API Key（见下一行），并且只接受白名单 IP。可选：`requireSigV4=true` 时还需要 AWS SigV4 签名（服务名 `execute-api`），调用方 IAM 身份需要 `execute-api:Invoke` 权限（部署输出 `InvokePolicyArn`） |
| API Key | 请求头 `x-api-key`（部署输出 `GetApiKeyCommand` 可取值） |
| 来源 IP | 只允许配置文件 `allowedSourceCidrs` 中的地址 |
| 编码 | 请求和响应都是 UTF-8 JSON |
| 限流 | 默认 5 次/秒，突发 10，每日 2000 次（可配置）。超限返回 429 `THROTTLED` / `QUOTA_EXCEEDED` |

统一响应格式：

```json
{
  "success": true,
  "code": "CREATED",
  "message": "中文提示，可直接展示给申请人或管理员",
  "data": { "...": "业务数据" },
  "requestId": "API Gateway 请求 ID，排查问题时提供"
}
```

### 6.2 开通：`POST /users`

| 参数 | 必填 | 说明 |
|---|---|---|
| `email` | 是 | 员工邮箱，统一转成小写。同时作为 Identity Center 用户名 |
| `displayName` | 是 | 员工姓名，例如“张三”“张三(Sam)” |
| `mode` | 是 | `SUBSCRIPTION`（订阅）或 `CREDIT_SHARING`（共享额度，也接受 `CREDIT_POOL`） |
| `tier` | 订阅时必填 | `PRO` / `PRO_PLUS` / `PRO_MAX` / `POWER`（也接受 `Pro+`、`Pro Max` 这类写法）。共享额度方式不能带这个参数 |
| `requestId` | 否 | 飞书审批单号，写入审计日志，便于追溯 |
| `givenName` / `familyName` | 否 | 不传时自动拆分：中文名首字为姓，支持常见复姓和“·”分隔；英文名最后一个词为姓 |
| `userName` | 否 | 自定义用户名（默认等于邮箱）。只允许字母、数字和 `+=,.@_-` |

请求示例：

```json
{ "email": "zhang.san@example.com", "displayName": "张三", "mode": "SUBSCRIPTION", "tier": "PRO", "requestId": "FS-20261128-001" }
```

成功（201）：

```json
{
  "success": true,
  "code": "CREATED",
  "message": "已为 张三（zhang.san@example.com）开通 Kiro Pro 订阅。请通知员工：打开 https://xxx.awsapps.com/start ，用户名填写 zhang.san@example.com，首次登录按页面提示获取邮箱验证码并设置密码。Kiro 权限生效可能需要一段时间。",
  "data": {
    "userId": "9a1b...", "userName": "zhang.san@example.com", "email": "zhang.san@example.com",
    "displayName": "张三", "givenName": "三", "familyName": "张",
    "plan": "PRO", "mode": "SUBSCRIPTION", "tier": "PRO", "label": "Pro 订阅", "group": "kiro-pro",
    "portalUrl": "https://xxx.awsapps.com/start", "idcRegion": "us-east-1",
    "loginGuide": ["打开 AWS 访问门户：…", "输入用户名 …", "按页面提示获取邮箱验证码…", "在 Kiro 中选择使用组织身份（IAM Identity Center）登录…"]
  },
  "requestId": "..."
}
```

邮箱已存在（409）：

```json
{
  "success": false,
  "code": "EMAIL_ALREADY_EXISTS",
  "message": "邮箱 zhang.san@example.com 已开通过 Kiro 账号（用户名：zhang.san@example.com，当前方案：Pro 订阅），无需重复申请。如需变更方案，请联系管理员。",
  "data": { "userId": "...", "userName": "...", "plans": [{ "plan": "PRO", "label": "Pro 订阅", "group": "kiro-pro" }] }
}
```

### 6.3 查询：`GET /users?email=`

找到时返回 200 `FOUND`，`data` 里包含：`exists=true`、`userId`、`userName`、`displayName`、`plans[]`、`managed`、`protectedGroups[]`。

未开通时也返回 200，`code=NOT_FOUND`，`data.exists=false`，方便飞书表单查重。

### 6.4 删除：`DELETE /users?email=&requestId=`

处理顺序：先把用户移出所有方案组（取消 Kiro 方案），再删除 Identity Center 用户。成功返回 200 `DELETED`，`message` 和 `data.billingNotes` 中带计费提示。例如：

> 已删除 张三（zhang.san@example.com）的 Kiro 账号。Pro 订阅在当月仍按全月计费，下个月 1 日起停止计费。

防误删规则：

- 用户属于“受保护组”（`protectedGroups`，例如管理员组）：返回 403 `USER_PROTECTED`，不做任何修改。
- 用户既不在任何方案组，也不是本接口创建的（没有 `UserType=KiroSubscriptionApi` 标记）：返回 403 `USER_NOT_MANAGED`，防止误删其他账号。
- 邮箱不存在：返回 404 `USER_NOT_FOUND`。重复删除也会得到这个提示。

### 6.5 错误码

| HTTP | code | 含义 / 处理建议 |
|---|---|---|
| 400 | `INVALID_JSON` | 请求体不是合法 JSON |
| 400 | `INVALID_PARAMETER` | 参数缺失或取值无效。`data.field` 指出出错的字段 |
| 400 | `PLAN_NOT_ENABLED` | 该方案未配置方案组。提示中会列出可选方案 |
| 403 | `NOT_FOUND` | 请求的路径或方法不存在（启用 SigV4 时，缺少签名会返回 `MISSING_AUTHENTICATION`） |
| 403 | `INVALID_SIGNATURE` / `EXPIRED_TOKEN` | 只在启用 SigV4 时出现：签名无效，或临时凭证过期 |
| 403 | `INVALID_API_KEY` | 缺少或无效的 `x-api-key` |
| 403 | `ACCESS_DENIED` | 来源 IP 不在白名单，`data.sourceIp` 会给出调用方的来源 IP，方便对照。启用 SigV4 时，也可能是 IAM 身份未授权 |
| 403 | `USER_PROTECTED` / `USER_NOT_MANAGED` | 防误删规则拒绝删除 |
| 404 | `USER_NOT_FOUND` | 删除时邮箱不存在（可能已删除） |
| 409 | `EMAIL_ALREADY_EXISTS` / `USERNAME_ALREADY_EXISTS` | 邮箱或用户名已存在，不重复创建 |
| 409 | `CONFLICT` / `QUOTA_EXCEEDED` | 并发修改（可重试），或 Identity Center 用户数达上限 |
| 429 | `THROTTLED` / `QUOTA_EXCEEDED` | 调用过于频繁或超出每日配额，稍后重试 |
| 500 | `CONFIG_ERROR` | 配置的方案组在 Identity Center 中不存在，需要管理员修正 |
| 502 | `UPSTREAM_ACCESS_DENIED` / `UPSTREAM_ERROR` / `UPSTREAM_UNAVAILABLE` | 调用 Identity Center 失败。开通时如果已建用户，会自动回滚 |
| 500 | `INTERNAL_ERROR` | 未预期错误。按 `requestId` 排查日志 |

## 7. 处理流程

**开通**

1. 校验参数（邮箱格式、mode 和 tier 组合、姓名）。
2. 找到方案对应的组。组不存在时直接返回 `CONFIG_ERROR`，不会创建任何东西。
3. 按邮箱查重：`GetUserId(emails.value)`，先查小写，再查原始大小写。存在则返回 409，并带出当前方案。然后按用户名查重。
4. `CreateUser`：写入 `UserName=邮箱`、姓名、主邮箱和 `UserType=KiroSubscriptionApi` 标记。如果并发导致唯一性冲突，同样返回 409。
5. `CreateGroupMembership`，把用户加入方案组。**失败时自动删除刚建的用户（回滚）**，保证可以直接重试。
6. 写审计日志，返回门户地址和登录指引。

**删除**

1. 按邮箱查用户。不存在返回 404。
2. 查用户所属组，判断受保护组和“是否由本系统管理”。
3. 依次移出方案组（取消 Kiro 方案），再 `DeleteUser`。如果删除用户失败，会提示“方案已取消，可直接重试”。重试时凭 `UserType` 标记继续删除。
4. 写审计日志，返回计费提示。

**幂等与重试建议（飞书侧）**

- 开通调用超时：先调查询接口确认。已存在且方案正确，就视为成功；不存在就重试。
- 409 `EMAIL_ALREADY_EXISTS` 属于业务结果，直接告诉申请人“已开通”。
- 429、502、504 可以退避重试；400、403、404 不要重试。

## 8. 安全设计

| 层面 | 措施 |
|---|---|
| 网络暴露 | Regional 公网端点，但资源策略对白名单以外的来源 IP **显式拒绝**（`NotIpAddress`），即使 API Key 正确也会被拒（已测试）。Lambda 安全组没有入站规则，只出站 443。整个方案没有 `0.0.0.0/0` 入站规则 |
| 认证 | 默认：所有方法都要求 API Key（`x-api-key`，API Gateway 原生功能），并且只接受白名单 IP。可选：`requireSigV4=true` 时，所有方法改为 `AWS_IAM`，必须用 SigV4 签名（推荐用 IAM Roles Anywhere 获取临时凭证） |
| 授权 | 资源策略同时用 Allow 和 Deny 限定来源 IP：只允许 `allowedSourceCidrs`。启用 SigV4 时，再限定为 `invokePrincipalArns` 中的 IAM 身份，并提供最小权限托管策略，只能调用本 API 的 `/users` |
| API Key | 每个 API Key 关联一个用量计划，带限流（默认 5 次/秒，突发 10）和每日配额（默认 2000 次）。API Key 相当于共享密钥：只发给客户后端，存放在密钥管理系统里，定期轮换。轮换步骤：新建 Key 并关联用量计划 → 后端切换到新 Key → 删除旧 Key。一旦泄露，立即删除并重建 |
| 最小权限 | Lambda 角色只有 identitystore 的 8 个用户/组操作（加上对应的 sso-directory 动作），资源限定在一个 Identity Store。不能访问 Kiro、计费或其他服务 |
| 应用层保护 | 只操作配置文件中的方案组；受保护组成员和非本系统管理的用户拒绝删除；开通失败自动回滚 |
| 数据与日志 | 不使用数据库。员工邮箱和姓名只存在 Identity Center 和审计日志里。不开启 API Gateway 执行日志（避免记录请求体）。网关错误信息里可能含签名细节的类型不回显原文 |
| 变更安全 | IP 白名单和调用方写在配置文件里，变更后通过 CDK 重新部署。CDK 会自动为新配置重新部署 Stage，约 1–3 分钟生效，有版本记录 |

## 9. 部署

### 9.1 前置条件

> 客户要手工完成的控制台步骤和上线验证清单，详见 `docs/deployment-guide.md`。

1. IAM Identity Center 已启用，记录区域和 Identity Store ID（`d-xxxxxxxxxx`）。门户地址形如 `https://<alias>.awsapps.com/start`。
2. 创建方案组。可以运行 `python3 scripts/setup_groups.py config/prod.json --apply` 批量创建。然后在 **Kiro 控制台** 绑定：
    - 订阅档位组：Subscriptions → Add group → 选择档位；
    - 共享额度组：Credit Sharing → Kiro Access Groups → Add group。
3. Identity Center → Settings → Authentication → Standard authentication → 勾选 **Send email OTP**。
4. 选定已有 VPC 的私有子网（建议 2 个可用区）。子网需要能访问 `identitystore.<IdC 区域>.amazonaws.com`：
    - 有 NAT 就可以；
    - 或者在 IdC 同区域部署时，创建 `com.amazonaws.<region>.identitystore` 接口终端节点。
5. 确认客户后端访问 AWS 时的**全部**出口 IP；如果启用 SigV4，还要确认调用用的 IAM 身份。注意：同一台服务器访问不同目的地可能走不同的出口（测试中就遇到过）。上线前用一次查询接口核对；如果被拒，返回信息和 API 访问日志里都能看到真实来源 IP。

### 9.2 配置文件 `config/<env>.json`

| 字段 | 说明 |
|---|---|
| `stackName` / `account` / `region` | Stack 名、部署账号、API 所在区域 |
| `vpcId` / `subnetIds` | 已有 VPC 和私有子网（不会新建 VPC） |
| `idcRegion` / `identityStoreId` / `portalUrl` | Identity Center 区域、Identity Store ID、门户地址 |
| `allowedSourceCidrs` | 允许调用的来源 IP，建议写客户后端服务器的出口 /32（禁止 `0.0.0.0/0`，前缀至少 /8） |
| `requireSigV4` | 是否额外要求 AWS SigV4 签名，默认 `false`，即只用 API Key + 来源 IP 白名单 |
| `invokePrincipalArns` | 仅在 `requireSigV4=true` 时使用：允许调用的 IAM 角色或用户 ARN |
| `planGroups` | 方案 → 组名映射：`PRO`、`PRO_PLUS`、`PRO_MAX`、`POWER`、`CREDIT_SHARING`，不用的方案不写 |
| `protectedGroups` | 受保护组（组内成员不能通过接口删除） |
| `logRetentionDays` / `throttle` / `dailyQuota` / `apiAccessLogs` | 日志保留天数、限流、每日配额、是否开启访问日志（需要账号已配置 API Gateway 的 CloudWatch 角色） |

### 9.3 部署命令与输出

```bash
npm ci
npx cdk bootstrap aws://<account>/<region>     # 每个账号/区域首次执行
npx cdk deploy -c config=prod
```

| 输出 | 用途 |
|---|---|
| `UsersEndpoint` | 接口地址 |
| `ApiKeyId` / `GetApiKeyCommand` | 获取 API Key 的值 |
| `AuthMode` | 当前认证方式：`API_KEY` 或 `SIGV4_AND_API_KEY` |
| `InvokePolicyArn` | 仅在 `requireSigV4=true` 时输出：附加给客户后端的 IAM 身份 |
| `FunctionLogGroup` | 审计日志所在的日志组 |

## 10. 飞书集成建议

| 环节 | 建议 |
|---|---|
| 审批表单 | 申请人邮箱（自动带出）、姓名、方案（下拉：Pro / Pro+ / Pro Max / Power / 共享额度）、审批单号 |
| 提交前 | 可调 `GET /users` 查重。已开通就提示申请人，避免无效审批 |
| 审批通过 | 调 `POST /users`。201 时把 `message` 或 `loginGuide` 通过飞书消息发给员工，可以加一句“Kiro 权限可能需要一段时间生效（最长 24 小时）”；409 时告诉申请人“已开通”；其他 4xx 转给管理员处理；429、5xx 退避重试 |
| 离职 / 停用 | HR 离职流程或管理员审批后调 `DELETE /users`，把返回的计费提示同步给管理员。返回 200 就表示账号已删除；Kiro 控制台里的记录可能延后更新 |
| 留档 | 在工单里保存 `userId` 和 `requestId`，用于账单对账和审计 |

## 11. 运维

**审计查询**（CloudWatch Logs Insights，日志组为 `FunctionLogGroup`）：

```
fields @timestamp, action, result, email, userId, plan, plans, requestId, caller, sourceIp, errorCode
| filter audit = "kiro-subscription-api"
| sort @timestamp desc
```

**建议告警**：

- Lambda `Errors` 大于 0；
- API Gateway `5XXError` 大于 0；
- `4XXError` 突增（可能有人在探测接口，或凭证、IP 配置出了问题）；
- 每日调用量接近配额。

**常见问题**

| 现象 | 排查 |
|---|---|
| 403 `ACCESS_DENIED`，提示里有 explicit deny | 来源 IP 不在白名单。响应里的 `data.sourceIp` 就是 API Gateway 看到的来源 IP，把它加进 `allowedSourceCidrs` 后重新部署。注意出口 IP 可能不止一个 |
| 403 `INVALID_API_KEY` | 没带请求头 `x-api-key`，或 Key 写错、已被删除 |
| 403 `NOT_FOUND` | 路径写错（正确路径是 `/v1/users`） |
| 500 `CONFIG_ERROR` | 方案组名和配置不一致，或组被删除 |
| 员工已开通但 Kiro 提示没有订阅 | 生效时间不固定（测试中从约 20 秒到 30 分钟以上不等，文档最长 24 小时，见第 5 节）。先确认该方案组已在 Kiro 控制台绑定、员工在正确的组里（可调 `GET /users` 查看）；超过 24 小时仍未生效时联系 AWS Support |
| 员工没有收到验证码邮件 | 检查 Send email OTP 是否开启，以及邮件是否进了垃圾箱（发件人 `no-reply@signin.aws` 或 `no-reply@login.awsapps.com`） |

## 12. 限制与风险

1. **生效时延不固定**：Kiro 文档说明，加入已绑定组的新成员最长可能需要 24 小时才生效。测试中第一次约 20 秒就出现了订阅，第二次 30 分钟以上仍未出现（见第 5 节）。开通提示里写的是“生效可能需要一段时间”。删除方向也是异步的，Kiro 控制台里的记录会延后更新（先显示 Pending，次日变为 CANCELLED，不计费）。计费按 Kiro 规则执行：订阅月中取消，当月按全月收费。
2. **接口看不到 Kiro 侧状态**：Kiro 侧的 Pending、Active、等待席位等状态目前没有公开 API。接口只保证 Identity Center 侧（用户和组）正确，Kiro 侧状态请在 Kiro 控制台查看。
3. **预付 Credit Sharing**：如果席位不足，新成员会处于“等待席位”状态；空出的席位需要管理员在 Kiro 控制台移除，否则会继续计费。
4. **计费**：订阅月中取消仍按全月收费。删除接口在提示里写明了这一点，飞书侧可以在离职审批中展示。
5. **会话**：删除用户后，已经建立的登录会话可能在过期前仍然有效。安全要求高的场景，可以在 Identity Center 中缩短会话时长。
6. **API Key 管理**：API Key 是共享密钥。一旦泄露，白名单 IP 内的任何人都能调用开通和删除接口。所以 API Key 只发给客户后端，存放在密钥管理系统里，定期轮换，泄露时立即删除重建。白名单尽量只写后端服务器的 /32，不要写整个公司的出口网段。安全要求更高时，可以打开 `requireSigV4`。

## 13. 后续可选增强

- 在 API Gateway 上加 AWS WAF（速率规则、托管规则组）。
- 如果客户后端迁到 AWS VPC 内，可以改成私有 REST API（execute-api 接口终端节点）。
- CloudWatch 告警和运维看板。
- 方案变更接口（需要管理员二次确认，并处理不可逆迁移）。
- 批量导入脚本（存量员工一次性迁移）。

## 附录 A：Lambda IAM 权限

```
identitystore:GetUserId, DescribeUser, CreateUser, DeleteUser, GetGroupId,
              CreateGroupMembership, DeleteGroupMembership, ListGroupMembershipsForMember
  资源：arn:aws:identitystore::<account>:identitystore/<d-xxxxxxxxxx>，以及 user/*、group/*、membership/*
sso-directory:（与上述操作对应的目录动作，Service Authorization Reference 要求同时授权）
  GetUserId, DescribeUser(s), CreateUser, DeleteUser, GetGroupId, AddMemberToGroup,
  RemoveMemberFromGroup, ListGroupsForMember, ListGroupsForUser
基础：AWSLambdaVPCAccessExecutionRole（写日志、管理 VPC 网卡）
```

## 附录 B：调用示例

Python（`scripts/call_api.py`）：

```bash
export KIRO_API_URL=<UsersEndpoint> KIRO_API_KEY=<API Key>
python3 scripts/call_api.py create --email zhang.san@example.com --name 张三 --mode SUBSCRIPTION --tier PRO --request-id FS-001
python3 scripts/call_api.py get    --email zhang.san@example.com
python3 scripts/call_api.py delete --email zhang.san@example.com --request-id FS-OFF-001
```

curl：

```bash
# 查询
curl -s -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=zhang.san%40example.com"
# 开通（共享额度）
curl -s -H "x-api-key: $KIRO_API_KEY" -H "Content-Type: application/json" \
  -d '{"email":"li.si@example.com","displayName":"李四","mode":"CREDIT_SHARING","requestId":"FS-002"}' \
  "$KIRO_API_URL"
# 删除
curl -s -X DELETE -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=li.si%40example.com&requestId=FS-OFF-002"
```

任何语言的 HTTP 客户端都能调用，加上请求头 `x-api-key` 即可。如果启用了 `requireSigV4`，可以用以下任一方式签名（服务名 `execute-api`）：

- `python3 scripts/call_api.py --sigv4 ...`；
- `curl --aws-sigv4`；
- 各语言 AWS SDK 自带的 SigV4 签名器。

## 附录 C：版权、许可与免责声明

- 版权：Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
- 许可：Apache License 2.0（见代码仓库中的 `LICENSE`）。
- 免责声明：

> Any sample code; software libraries; command line tools; proofs of concept; templates; other related technology; or other material is provided to you as AWS Content under the AWS Customer Agreement (https://aws.amazon.com/agreement/), or the relevant written agreement between you and AWS governing your use of AWS Services (whichever applies). AWS Content is AWS Confidential Information, as defined by the AWS Customer Agreement. You are responsible for testing, securing, and optimizing the AWS Content, such as sample code, as appropriate for production grade use based on your specific business requirements, including any quality control practices and standards. You should not use this AWS Content in your production accounts, in a production environment or on production or other critical data. Deploying AWS Content may incur AWS charges for creating or using AWS chargeable resources or any associated use of AWS Services, such as running Amazon EC2 instances or using Amazon S3 storage.
