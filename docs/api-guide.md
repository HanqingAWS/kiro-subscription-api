# kiro-subscription-api 接口说明与测试命令

> Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.

本文档说明 3 个接口（开通、查询、删除）的参数、响应和错误码，并附上可以直接复制执行的 curl 演示命令。设计细节见 `docs/design.md`。

## 1. 基本信息

| 项目 | 说明 |
|---|---|
| 接口地址 | `https://{apiId}.execute-api.{region}.amazonaws.com/v1/users`（部署输出 `UsersEndpoint`） |
| 认证 | 每个请求都要带请求头 `x-api-key: <API Key>`（部署输出 `GetApiKeyCommand` 可取得），并且只接受白名单来源 IP（配置项 `allowedSourceCidrs`） |
| 编码 | 请求和响应都是 UTF-8 JSON。`POST` 请求需要带 `Content-Type: application/json` |
| 限流 | 默认 5 次/秒、突发 10，每日 2000 次（可配置）。超出返回 429 |
| 邮箱 | 不区分大小写，接口内部统一转成小写 |

所有接口（包括网关层的错误）都返回同一种格式：

```json
{
  "success": true,
  "code": "CREATED",
  "message": "中文提示，可以直接展示给申请人或管理员",
  "data": { },
  "requestId": "请求 ID，排查问题时提供给管理员"
}
```

## 2. 接口一览

| 接口 | 方法与路径 | 作用 | 成功状态码 |
|---|---|---|---|
| 开通 | `POST /v1/users` | 创建 Identity Center 用户，并加入对应的 Kiro 方案组 | 201 |
| 查询 | `GET /v1/users?email=` | 查询员工是否已开通，以及当前方案 | 200 |
| 删除 | `DELETE /v1/users?email=&requestId=` | 先移出方案组（取消 Kiro 方案），再删除 Identity Center 用户 | 200 |

## 3. 开通：`POST /v1/users`

### 3.1 请求头

| 请求头 | 必选 | 说明 |
|---|---|---|
| `x-api-key` | 必选 | API Key |
| `Content-Type` | 必选 | 固定为 `application/json` |

### 3.2 请求体参数

| 参数 | 类型 | 必选 | 说明 | 示例 |
|---|---|---|---|---|
| `email` | string | **必选** | 员工邮箱，最长 254 个字符。会转成小写，同时用作 Identity Center 的用户名 | `zhang.san@example.com` |
| `displayName` | string | **必选** | 员工姓名，最长 128 个字符 | `张三` |
| `mode` | string | **必选** | 开通方式：`SUBSCRIPTION`（订阅）或 `CREDIT_SHARING`（共享额度，也接受 `CREDIT_POOL`） | `SUBSCRIPTION` |
| `tier` | string | **条件必选** | `mode=SUBSCRIPTION` 时必选，可选值 `PRO` / `PRO_PLUS` / `PRO_MAX` / `POWER`（也接受 `Pro+`、`Pro Max` 这类写法）。`mode=CREDIT_SHARING` 时不能传 | `PRO` |
| `requestId` | string | 可选 | 飞书审批单号，写入审计日志，便于追溯。最长 128 个字符 | `FS-20261128-001` |
| `givenName` | string | 可选 | 名。不传时从 `displayName` 自动拆分 | `三` |
| `familyName` | string | 可选 | 姓。不传时自动拆分：中文名首字为姓，支持常见复姓和“·”分隔；英文名取最后一个词为姓 | `张` |
| `userName` | string | 可选 | 自定义 Identity Center 用户名，默认等于邮箱。只能用字母、数字和 `+=,.@_-`，最长 128 个字符，不能是 `Administrator` | `e1001` |

各方案与参数的对应关系：

| 方案 | `mode` | `tier` |
|---|---|---|
| Pro 订阅 | `SUBSCRIPTION` | `PRO` |
| Pro+ 订阅 | `SUBSCRIPTION` | `PRO_PLUS` |
| Pro Max 订阅 | `SUBSCRIPTION` | `PRO_MAX` |
| Power 订阅 | `SUBSCRIPTION` | `POWER` |
| Credit Sharing（共享额度） | `CREDIT_SHARING` | 不传 |

### 3.3 成功响应（201 `CREATED`）

`data` 字段：

| 字段 | 说明 |
|---|---|
| `userId` | Identity Center 用户 ID。**建议在飞书工单里保存**，用于账单对账 |
| `userName` / `email` / `displayName` / `givenName` / `familyName` | 实际写入的用户信息 |
| `plan` / `mode` / `tier` / `label` / `group` | 开通的方案、中文名称和对应的方案组 |
| `portalUrl` / `idcRegion` | AWS 访问门户地址和 Identity Center 区域 |
| `loginGuide` | 4 步登录指引，可以直接放进飞书通知发给员工 |

示例：

```json
{
  "success": true,
  "code": "CREATED",
  "message": "已为 张三（zhang.san@example.com）开通 Kiro Pro 订阅。请通知员工：打开 https://xxx.awsapps.com/start ，用户名填写 zhang.san@example.com，首次登录按页面提示获取邮箱验证码并设置密码。Kiro 权限生效可能需要一段时间。",
  "data": {
    "userId": "e8715340-....", "userName": "zhang.san@example.com", "email": "zhang.san@example.com",
    "displayName": "张三", "givenName": "三", "familyName": "张",
    "plan": "PRO", "mode": "SUBSCRIPTION", "tier": "PRO", "label": "Pro 订阅", "group": "kiro-pro",
    "portalUrl": "https://xxx.awsapps.com/start", "idcRegion": "us-east-1",
    "loginGuide": ["打开 AWS 访问门户：…", "输入用户名 …", "按页面提示获取邮箱验证码…并设置密码", "在 Kiro 中选择使用组织身份（IAM Identity Center）登录…"]
  },
  "requestId": "..."
}
```

### 3.4 失败响应

| HTTP | `code` | 什么时候出现 | 处理建议 |
|---|---|---|---|
| 400 | `INVALID_JSON` | 请求体不是合法的 JSON | 检查请求体 |
| 400 | `INVALID_PARAMETER` | 参数缺失或取值无效，`data.field` 会指出是哪个字段 | 按 `message` 修正后重试 |
| 400 | `PLAN_NOT_ENABLED` | 该方案没有配置方案组，`message` 会列出可选方案 | 换一个方案，或请管理员配置 |
| 409 | `EMAIL_ALREADY_EXISTS` | 邮箱已开通（不区分大小写），`data.plans` 是当前方案 | 告诉申请人“已开通”；如需变更方案，请联系管理员 |
| 409 | `USERNAME_ALREADY_EXISTS` | 用户名已被其他账号占用 | 换一个 `userName`，或请管理员处理 |
| 409 | `CONFLICT` / `QUOTA_EXCEEDED` | Identity Center 正在被并发修改，或用户数已达上限 | 前者稍后重试；后者请管理员处理 |
| 429 | `THROTTLED` | Identity Center 请求过于频繁 | 退避后重试 |
| 500 | `CONFIG_ERROR` | 配置的方案组在 Identity Center 中不存在 | 由管理员修正配置 |
| 502 | `UPSTREAM_*` | 调用 Identity Center 失败（已自动回滚，没有留下半成品） | 稍后重试 |

## 4. 查询：`GET /v1/users`

### 4.1 参数

| 参数 | 位置 | 必选 | 说明 | 示例 |
|---|---|---|---|---|
| `x-api-key` | 请求头 | **必选** | API Key | |
| `email` | 查询字符串 | **必选** | 员工邮箱，需要 URL 编码（`@` 写成 `%40`） | `zhang.san%40example.com` |

### 4.2 响应（都是 200）

| 情况 | `code` | `data` |
|---|---|---|
| 已开通 | `FOUND` | `exists=true`、`userId`、`userName`、`displayName`、`email`、`plans[]`（当前方案）、`createdByApi`（是否由本接口创建）、`managed`（本接口能否删除）、`protectedGroups[]`、`portalUrl` |
| 未开通 | `NOT_FOUND` | `exists=false`、`email` |

可以在飞书提单前调用一次查重，避免无效审批。

### 4.3 失败响应

| HTTP | `code` | 什么时候出现 |
|---|---|---|
| 400 | `INVALID_PARAMETER` | 缺少 `email`（网关直接拦截），或邮箱格式不正确 |

## 5. 删除：`DELETE /v1/users`

### 5.1 参数

| 参数 | 位置 | 必选 | 说明 | 示例 |
|---|---|---|---|---|
| `x-api-key` | 请求头 | **必选** | API Key | |
| `email` | 查询字符串 | **必选** | 员工邮箱（URL 编码） | `zhang.san%40example.com` |
| `requestId` | 查询字符串 | 可选 | 离职或停用审批单号，写入审计日志。最长 128 个字符 | `FS-OFF-001` |

处理顺序：先把用户移出所有 Kiro 方案组（取消方案），再删除 Identity Center 用户。

### 5.2 成功响应（200 `DELETED`）

`data` 字段：`userId`、`userName`、`displayName`、`email`、`plansRemoved[]`（已取消的方案）、`billingNotes[]`（计费提示）。例如：

> 已删除 张三（zhang.san@example.com）的 Kiro 账号。Pro 订阅在当月仍按全月计费，下个月 1 日起停止计费。

### 5.3 失败响应

| HTTP | `code` | 什么时候出现 | 处理建议 |
|---|---|---|---|
| 404 | `USER_NOT_FOUND` | 邮箱不存在（可能已经删除） | 视为已完成，不需要重试 |
| 403 | `USER_PROTECTED` | 用户属于受保护组（例如管理员组），接口拒绝删除 | 由管理员在控制台处理 |
| 403 | `USER_NOT_MANAGED` | 用户既不在任何方案组，也不是本接口创建的，为防误删而拒绝 | 由管理员在控制台处理 |
| 400 | `INVALID_PARAMETER` | 缺少 `email`，或邮箱格式不正确 | 修正参数 |
| 502 | `UPSTREAM_*` | 方案已取消，但删除用户失败 | 直接重试删除 |

## 6. 通用错误（网关层，所有接口都可能出现）

| HTTP | `code` | 原因 | 处理建议 |
|---|---|---|---|
| 403 | `INVALID_API_KEY` | 没带 `x-api-key`，或 Key 错误或已删除 | 检查 API Key |
| 403 | `ACCESS_DENIED` | 来源 IP 不在白名单，`data.sourceIp` 是网关看到的来源 IP | 把该 IP 加进 `allowedSourceCidrs` 后重新部署（约 1–3 分钟生效） |
| 403 | `NOT_FOUND` | 路径或方法不存在（正确路径是 `/v1/users`） | 检查 URL |
| 429 | `THROTTLED` / `QUOTA_EXCEEDED` | 调用太频繁，或超出每日配额 | 退避后重试 |
| 502 / 504 | `BACKEND_ERROR` / `BACKEND_TIMEOUT` | 后端异常或超时 | 先用查询接口确认结果，再决定是否重试 |
| 500 | `INTERNAL_ERROR` | 未预期的错误 | 把 `requestId` 提供给管理员排查 |

## 7. 演示用 curl 命令

### 7.1 准备

前提：方案组已经在 Kiro 控制台绑定到对应方案（见 `docs/deployment-guide.md` 第 2 步）。如果没有绑定，开通接口仍然返回 201，但 Kiro 里看不到订阅。

在白名单内的机器上执行。`<StackName>` 是部署时的 Stack 名，例如 `KiroSubscriptionApi`。

```bash
export KIRO_API_URL=$(aws cloudformation describe-stacks --stack-name <StackName> \
  --query "Stacks[0].Outputs[?OutputKey=='UsersEndpoint'].OutputValue" --output text)
KEY_ID=$(aws cloudformation describe-stacks --stack-name <StackName> \
  --query "Stacks[0].Outputs[?OutputKey=='ApiKeyId'].OutputValue" --output text)
export KIRO_API_KEY=$(aws apigateway get-api-key --api-key "$KEY_ID" --include-value --query value --output text)
```

演示邮箱都用 `example.com`，不会真的发邮件。如果演示环境的方案组已经在 Kiro 侧绑定，开通的演示用户会出现在 Kiro 控制台中（Pending 状态，员工没登录就不计费），演示结束后请删除。

建议的演示顺序：开通（7.2）→ 查询（7.3）→ 重复申请（7.2 第 4 条）→ 删除（7.4）→ 安全门禁（7.5）。

### 7.2 开通

```bash
# 1. Pro 订阅 -> 201 CREATED
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" -H "Content-Type: application/json" \
  -d '{"email":"zhang.san.test@example.com","displayName":"张三","mode":"SUBSCRIPTION","tier":"PRO","requestId":"FS-001"}' "$KIRO_API_URL"

# 2. Pro+ 订阅（复姓自动拆分：姓为“欧阳”）-> 201
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" -H "Content-Type: application/json" \
  -d '{"email":"ouyang.test@example.com","displayName":"欧阳娜娜","mode":"SUBSCRIPTION","tier":"PRO_PLUS"}' "$KIRO_API_URL"

# 3. Credit Sharing（不带 tier）-> 201
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" -H "Content-Type: application/json" \
  -d '{"email":"li.si.test@example.com","displayName":"李四","mode":"CREDIT_SHARING"}' "$KIRO_API_URL"

# 4. 重复申请（邮箱大小写不同）-> 409 EMAIL_ALREADY_EXISTS，并返回当前方案
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" -H "Content-Type: application/json" \
  -d '{"email":"ZHANG.SAN.TEST@example.com","displayName":"张三","mode":"SUBSCRIPTION","tier":"POWER"}' "$KIRO_API_URL"

# 5. 参数错误：订阅方式不带 tier -> 400 INVALID_PARAMETER（data.field=tier）
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" -H "Content-Type: application/json" \
  -d '{"email":"wang.wu.test@example.com","displayName":"王五","mode":"SUBSCRIPTION"}' "$KIRO_API_URL"

# 6. 参数错误：mode 取值无效 -> 400 INVALID_PARAMETER
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" -H "Content-Type: application/json" \
  -d '{"email":"wang.wu.test@example.com","displayName":"王五","mode":"FREE"}' "$KIRO_API_URL"
```

### 7.3 查询

```bash
# 1. 已开通 -> 200 FOUND（plans 是当前方案）
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=zhang.san.test%40example.com"

# 2. 未开通 -> 200 NOT_FOUND（exists=false）
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=nobody%40example.com"

# 3. 缺少 email -> 400 INVALID_PARAMETER（网关直接拦截）
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL"
```

### 7.4 删除

```bash
# 1. 删除 -> 200 DELETED，带计费提示
curl -s -w '\nHTTP %{http_code}\n' -X DELETE -H "x-api-key: $KIRO_API_KEY" \
  "$KIRO_API_URL?email=zhang.san.test%40example.com&requestId=FS-OFF-001"

# 2. 再删一次 -> 404 USER_NOT_FOUND
curl -s -w '\nHTTP %{http_code}\n' -X DELETE -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=zhang.san.test%40example.com"

# 3. 清理另外两个演示用户 -> 200
curl -s -w '\nHTTP %{http_code}\n' -X DELETE -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=ouyang.test%40example.com"
curl -s -w '\nHTTP %{http_code}\n' -X DELETE -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=li.si.test%40example.com"
```

### 7.5 安全门禁

```bash
# 1. 不带 API Key -> 403 INVALID_API_KEY
curl -s -w '\nHTTP %{http_code}\n' "$KIRO_API_URL?email=nobody%40example.com"

# 2. API Key 错误 -> 403 INVALID_API_KEY
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: wrong-key" "$KIRO_API_URL?email=nobody%40example.com"

# 3. 路径写错 -> 403 NOT_FOUND
curl -s -w '\nHTTP %{http_code}\n' -H "x-api-key: $KIRO_API_KEY" "${KIRO_API_URL%/users}/user"
```

在白名单以外的机器上执行，即使带正确的 API Key，也会返回 403 `ACCESS_DENIED`，`data.sourceIp` 是那台机器的出口 IP。

如果想看排版后的 JSON：去掉 `-w '...'`，在命令末尾加 `| python3 -m json.tool --no-ensure-ascii`。

## 8. 演示时可以顺带说明的要点

- **生效时间**：开通接口约 1 秒返回，但员工加入已绑定的方案组后，Kiro 侧**最长 24 小时**才出现订阅（Kiro 文档说明；测试中 2.5 小时以上仍未生效）。订阅先是 Pending，员工首次登录后变为 Active，从这时开始计费。**演示时请提前一天开通演示账号**，否则演示过程中在 Kiro 控制台可能还看不到订阅。
- **员工登录**：员工打开 `portalUrl`，输入用户名（即邮箱），按提示获取邮件验证码并设置密码，然后在 Kiro 里选择组织身份（IAM Identity Center）登录。
- **删除与计费**：订阅月中取消，当月仍按全月计费，下个月 1 日停止。删除后，Kiro 控制台里的记录可能延后更新。
- **方案变更**：本接口不提供方案切换（订阅迁到 Credit Sharing 后不可逆）。员工已存在时，开通接口返回 409 并告知当前方案；需要变更时由管理员在控制台处理。
- **审计**：每次调用都会在 CloudWatch Logs 里留下结构化审计记录，包括动作、结果、邮箱、userId、方案、审批单号、来源 IP 和 API Key ID。
