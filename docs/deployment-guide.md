# kiro-subscription-api 部署手册（客户操作）

> Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.

部署分两部分：

- **A. 控制台一次性配置（第 1–3 步）**：建方案组、在 Kiro 控制台绑定方案、开启邮件验证码。Kiro 的方案绑定没有公开 API，**CDK 不会自动完成**，需要管理员手工操作。
- **B. CDK 部署与验证（第 4–8 步）**。

> ⚠️ **最容易漏的是第 2 步。** 方案组只在 Identity Center 里建好、没有在 Kiro 控制台绑定方案时，开通接口照样返回 201，员工也会被加进组里，**但 Kiro 里不会有订阅**。

## 第 1 步：在 IAM Identity Center 创建方案组

每个要使用的方案建一个组，没用到的方案不用建。组名可以自定义，但必须和配置文件 `planGroups` 里写的一致。建议使用下面的组名：

| 方案 | 建议组名 | 配置项 |
|---|---|---|
| Pro 订阅 | `kiro-pro` | `planGroups.PRO` |
| Pro+ 订阅 | `kiro-pro-plus` | `planGroups.PRO_PLUS` |
| Pro Max 订阅 | `kiro-pro-max` | `planGroups.PRO_MAX` |
| Power 订阅 | `kiro-power` | `planGroups.POWER` |
| Credit Sharing（共享额度） | `kiro-credit-sharing` | `planGroups.CREDIT_SHARING` |
| （可选）受保护组，例如管理员 | `kiro-admins` | `protectedGroups` |

创建方式（二选一）：

- 控制台：IAM Identity Center → Groups → Create group。
- 脚本：先写好第 5 步的配置文件，然后执行 `python3 scripts/setup_groups.py config/prod.json --apply`。不加 `--apply` 时只检查，不创建。

## 第 2 步：在 Kiro 控制台把每个组绑定到方案（必做，只需一次）

打开 Kiro 控制台，区域选 Kiro profile 所在的区域（例如 us-east-1）：

| 组 | 在 Kiro 控制台的操作 |
|---|---|
| `kiro-pro` / `kiro-pro-plus` / `kiro-pro-max` / `kiro-power` | 进入 Users & Groups（订阅管理）页面 → Groups → Add group，选择该组，再选择对应档位（Pro / Pro+ / Pro Max / Power）并确认。每个档位组都操作一次 |
| `kiro-credit-sharing` | 进入 Credit Sharing → Kiro Access Groups → Add group，选择该组并确认。如果共享池是预付（Prepaid）模式，还要确认已购买足够的席位 |

控制台菜单名称可能随版本略有调整，以 Kiro 控制台实际显示为准。

注意事项：

- 一个组只绑定一个方案。
- 不要把同一个员工放进多个方案组：订阅会按最高档计费；从订阅迁到 Credit Sharing 后不可逆。
- 绑定空组不产生费用，只有组内成员才会被订阅。员工首次登录 Kiro 之前，订阅状态是 Pending，不计费。
- 生效时间：员工加入**已绑定**的组之后，Kiro 侧**最长 24 小时**才出现订阅（Kiro 文档说明；测试中 2.5 小时以上仍未生效）。只有在组刚绑定的那一刻加入的成员，才约 20 秒生效。上线验证和演示请提前一天开通测试账号。

## 第 3 步：开启邮件验证码（Email OTP）

用 API 创建的用户没有密码。开启这个设置后，员工第一次登录门户时会收到验证码邮件，再自己设置密码。

操作路径：IAM Identity Center → Settings → Authentication → Standard authentication → Configure → 勾选 **Send email OTP for users created from API** → Save。

## 第 4 步：准备网络

- 选一个已有 VPC，准备 2 个私有子网（建议分布在不同可用区）。CDK 不会新建 VPC。
- 子网需要能访问 `identitystore.<IdC 区域>.amazonaws.com`：
    - 有 NAT 即可；
    - 也可以在 Identity Center 所在区域部署，并创建 `com.amazonaws.<region>.identitystore` 接口终端节点。
- 确认客户后端访问 AWS 时的**全部**出口 IP（建议写成 /32）。同一台服务器访问不同目的地时，可能会走不同的出口。

## 第 5 步：编写配置文件

`cp config/example.json config/prod.json`，然后修改下面这些字段：

| 字段 | 说明 |
|---|---|
| `stackName` / `account` / `region` | Stack 名、部署账号、API 所在区域 |
| `vpcId` / `subnetIds` | 第 4 步准备的 VPC 和私有子网 |
| `idcRegion` / `identityStoreId` / `portalUrl` | Identity Center 所在区域、Identity Store ID（`d-xxxxxxxxxx`）、门户地址（`https://<alias>.awsapps.com/start`） |
| `allowedSourceCidrs` | 客户后端的出口 IP（禁止 `0.0.0.0/0`） |
| `planGroups` | 第 1 步建的组名，没用到的方案不写 |
| `protectedGroups` | （可选）受保护组，组内成员不能通过接口删除 |
| `requireSigV4` | 默认 `false`。设为 `true` 时，还要求 AWS SigV4 签名 |

## 第 6 步：部署

```bash
npm ci
npx cdk bootstrap aws://<account>/<region>     # 每个账号/区域只需执行一次
npx cdk deploy -c config=prod
```

部署输出：

| 输出 | 用途 |
|---|---|
| `UsersEndpoint` | 接口地址 |
| `GetApiKeyCommand` | 获取 API Key 值的命令 |
| `FunctionLogGroup` | 审计日志所在的日志组 |

## 第 7 步：获取并保管 API Key

执行部署输出中 `GetApiKeyCommand` 给出的命令，拿到 API Key，然后交给客户后端。API Key 要存放在密钥管理系统里，定期轮换；一旦泄露，立即删除并重建。

## 第 8 步：上线前验证（约 10 分钟）

命令写法见 `docs/api-guide.md` 第 7 节。

| # | 操作 | 期望结果 | 不符合时 |
|---|---|---|---|
| 1 | 在客户后端服务器上调用查询接口（任意邮箱） | 200 `NOT_FOUND` | 403 `ACCESS_DENIED`：把响应里的 `data.sourceIp` 加进 `allowedSourceCidrs`，重新部署 |
| 2 | 开通一个测试员工（`mode=SUBSCRIPTION`、`tier=PRO`） | 201 `CREATED`；Identity Center 中该用户属于 `kiro-pro` 组 | 500 `CONFIG_ERROR`：组名和配置不一致（回到第 1 步） |
| 3 | 在 Kiro 控制台查看该员工 | 出现 Pro 订阅，状态 Pending | 没有出现：先确认第 2 步已绑定。新成员最长 24 小时才生效，第二天再看；超过 24 小时仍没有，联系 AWS Support |
| 4 | （建议）用一个真实员工走完整登录流程：门户 → 邮件验证码 → 设置密码 → Kiro 选择组织身份登录 | 登录成功，订阅变为 Active | 收不到验证码：检查第 3 步 |
| 5 | 删除测试员工 | 200 `DELETED` | — |

## 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| 开通返回 201，但 Kiro 里没有订阅 | 第 2 步没有绑定；或者已经绑定，但新成员要等同步（最长 24 小时） |
| 500 `CONFIG_ERROR` | 配置里的组名在 Identity Center 中不存在 |
| 员工收不到验证码邮件 | 第 3 步没有开启，或邮件进了垃圾箱（发件人 `no-reply@signin.aws` / `no-reply@login.awsapps.com`） |
| 403 `ACCESS_DENIED` | 来源 IP 不在白名单（`data.sourceIp` 是网关看到的 IP） |
| 403 `INVALID_API_KEY` | 没带 `x-api-key`，或 Key 错误、已被删除 |

接入飞书的建议见 `docs/design.md` 第 10 节；接口参数见 `docs/api-guide.md`。
