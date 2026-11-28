# kiro-subscription-api

> Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.

飞书审批通过后，客户后端调用本 API，在 IAM Identity Center 中自动创建员工账号，并开通 Kiro（订阅档位或 Credit Sharing）。员工离职时调用删除接口：先取消 Kiro 方案，再删除账号。

- **只用公开 API**：Lambda 只调用 `identitystore`。Kiro 方案通过“组映射”生效：每个方案对应一个 Identity Center 组，管理员在 Kiro 控制台里把组绑定到方案，只需绑定一次。
- **简单安全**：公网 Regional REST API，用 **API Key（请求头 `x-api-key`）+ 来源 IP 白名单** 控制访问。资源策略对白名单以外的 IP 显式拒绝，并有限流和每日配额；需要更强认证时，可以打开 `requireSigV4`，再叠加 IAM 签名。没有 `0.0.0.0/0` 入站规则。
- **部署**：CDK（TypeScript）。Lambda 部署到指定的已有 VPC 和子网，不会新建 VPC。

**生效时间**：开通接口约 1 秒返回。但员工加入**已绑定**的方案组后（日常开通都是这种情况），Kiro 侧**最长 24 小时**才出现订阅：这是 Kiro 文档的说明，测试中 2.5 小时以上仍未生效。只有在组刚绑定时加入的成员，才约 20 秒生效。请按“最长 24 小时”告知员工，详见 `docs/design.md` 第 5 节。

## 架构

![总体架构](docs/architecture.svg)

- **入口**：客户后端（飞书审批）通过 HTTPS 调用 API Gateway。请求依次经过三道门禁：来源 IP 白名单、API Key、限流和每日配额；可选再叠加 SigV4 签名。
- **处理**：Lambda 部署在客户已有 VPC 的私有子网里，经 NAT 或 VPC Endpoint 调用 IAM Identity Center（identitystore）的公开 API，负责创建或删除用户、把用户加入或移出方案组。
- **生效**：每个方案组在 Kiro 控制台一次性绑定到订阅档位或 Credit Sharing，员工加入组就获得对应方案（见 `docs/deployment-guide.md` 第 2 步）。
- **审计与登录**：审计日志写入 CloudWatch Logs。员工首次登录时，Identity Center 会发送邮件验证码，员工用它设置密码。

## 目录

| 路径 | 说明 |
|---|---|
| `lambda/app/` | Lambda 代码（Python 3.14，无第三方依赖） |
| `lib/`、`bin/` | CDK Stack 和配置校验 |
| `config/example.json` | 配置模板 |
| `docs/deployment-guide.md` | **部署手册**：客户需要手工完成的控制台步骤（建组、在 Kiro 绑定方案、开启邮件验证码），以及部署和上线验证 |
| `docs/api-guide.md` | **接口说明与 curl 演示命令**（每个接口的必选/可选参数、响应、错误码） |
| `docs/design.md` | 设计文档（接口规范、安全设计、实测数据、运维） |
| `scripts/setup_groups.py` | 检查或创建方案组 |
| `scripts/call_api.py` | Python 调用示例 |
| `tests/unit/` | 单元测试：`cd tests/unit && python3 -m unittest` |
| `tests/e2e/run_e2e.py` | 端到端测试（会在真实 IdC 中创建并删除测试用户） |

## 部署步骤

> 完整步骤见 **`docs/deployment-guide.md`**。注意：方案组必须在 Kiro 控制台绑定到方案，否则开通接口返回 201，但 Kiro 里不会有订阅。

1. **准备 IAM Identity Center**
    1. 创建方案组，组名写进配置文件。可以用 `python3 scripts/setup_groups.py config/prod.json --apply` 批量创建。
    2. 在 Kiro 控制台把各组绑定到对应方案，只需做一次：
        - 订阅档位组：Subscriptions → Add group → 选择档位（Pro / Pro+ / Pro Max / Power）；
        - Credit Sharing 组：Credit Sharing → Kiro Access Groups → Add group。
    3. 在 IdC 中依次进入 Settings → Authentication → Standard authentication，勾选 **Send email OTP**。开启后，用 API 创建的用户第一次登录时会收到验证码邮件，用来设置密码。
2. **准备网络**：选定已有 VPC 的私有子网。子网要能访问 `identitystore.<idcRegion>.amazonaws.com`，有 NAT 就行；如果和 IdC 在同一区域，也可以改用 `com.amazonaws.<region>.identitystore` 接口终端节点。
3. **编写配置**：`cp config/example.json config/prod.json`，然后按实际值修改。`allowedSourceCidrs` 写客户后端服务器的出口 IP（建议 /32）。字段说明见 `lib/config.ts`。
4. **部署**：
    ```bash
    npm ci
    npx cdk bootstrap aws://<account>/<region>   # 首次
    npx cdk deploy -c config=prod
    ```
5. **获取 API Key**：运行部署输出 `GetApiKeyCommand` 里的命令。API Key 只发给客户后端，存放在密钥管理系统里，并定期轮换。
6. 修改 IP 白名单后要重新部署，约 1–3 分钟生效。如果请求被拒，返回的 `data.sourceIp` 就是 API Gateway 看到的来源 IP。

## 接口

完整参数说明和演示命令见 `docs/api-guide.md`。基础地址取自部署输出 `UsersEndpoint`，例如 `https://xxxx.execute-api.us-east-1.amazonaws.com/v1/users`。每个请求都要带请求头 `x-api-key`。

| 方法 | 用途 | 参数 |
|---|---|---|
| `POST /users` | 开通 | JSON 请求体，字段见下表 |
| `GET /users?email=` | 查询 | `email` |
| `DELETE /users?email=&requestId=` | 删除 | `email`（必填）、`requestId`（可选） |

开通接口的请求字段：

| 字段 | 说明 |
|---|---|
| `email` | 必填 |
| `displayName` | 必填 |
| `mode` | `SUBSCRIPTION` 或 `CREDIT_SHARING` |
| `tier` | 订阅时必填：`PRO` / `PRO_PLUS` / `PRO_MAX` / `POWER` |
| `requestId` | 可选，飞书审批单号 |
| `givenName` / `familyName` / `userName` | 可选 |

响应统一为 `{"success": bool, "code": "...", "message": "中文提示", "data": {...}, "requestId": "..."}`。

```bash
export KIRO_API_URL=<UsersEndpoint> KIRO_API_KEY=<API Key>
# 查询
curl -s -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=zhang.san%40example.com"
# 开通（Pro 订阅）
curl -s -H "x-api-key: $KIRO_API_KEY" -H "Content-Type: application/json" \
  -d '{"email":"zhang.san@example.com","displayName":"张三","mode":"SUBSCRIPTION","tier":"PRO","requestId":"FS-001"}' \
  "$KIRO_API_URL"
# 删除
curl -s -X DELETE -H "x-api-key: $KIRO_API_KEY" "$KIRO_API_URL?email=zhang.san%40example.com&requestId=FS-OFF-001"
```

## 审计

每次开通、删除和被拒绝的操作，都会在 Lambda 日志组（部署输出 `FunctionLogGroup`）里写一条结构化 JSON。可以用 CloudWatch Logs Insights 查询：

```
fields @timestamp, action, result, email, userId, plan, requestId, apiKeyId, sourceIp, errorCode
| filter audit = "kiro-subscription-api"
| sort @timestamp desc
```

Kiro 账单（CUR）里只有 Identity Center 的 userId。建议飞书工单保存接口返回的 `userId`，再配合审计日志对账。

## 许可与免责声明

本项目以 Apache License 2.0 授权，见 `LICENSE`。

Any sample code; software libraries; command line tools; proofs of concept; templates; other related technology; or other material is provided to you as AWS Content under the AWS Customer Agreement (https://aws.amazon.com/agreement/), or the relevant written agreement between you and AWS governing your use of AWS Services (whichever applies). AWS Content is AWS Confidential Information, as defined by the AWS Customer Agreement. You are responsible for testing, securing, and optimizing the AWS Content, such as sample code, as appropriate for production grade use based on your specific business requirements, including any quality control practices and standards. You should not use this AWS Content in your production accounts, in a production environment or on production or other critical data. Deploying AWS Content may incur AWS charges for creating or using AWS chargeable resources or any associated use of AWS Services, such as running Amazon EC2 instances or using Amazon S3 storage.
