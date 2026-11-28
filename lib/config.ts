// Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
// SPDX-License-Identifier: Apache-2.0
import * as fs from 'fs';
import * as path from 'path';

/** 方案键：订阅四个档位 + 共享额度。 */
export const PLAN_KEYS = ['PRO', 'PRO_PLUS', 'PRO_MAX', 'POWER', 'CREDIT_SHARING'] as const;
export type PlanKey = (typeof PLAN_KEYS)[number];

export interface KiroApiConfig {
  /** CloudFormation Stack 名称 */
  stackName: string;
  /** 部署账号与区域（API Gateway / Lambda 所在区域） */
  account: string;
  region: string;
  /** 已有 VPC 与私有子网（Lambda 放在这里，需能通过 NAT 或 VPC Endpoint 访问 identitystore） */
  vpcId: string;
  subnetIds: string[];
  /** IAM Identity Center 所在区域与 Identity Store ID（d-xxxxxxxxxx） */
  idcRegion: string;
  identityStoreId: string;
  /** AWS 访问门户地址，返回给员工登录用 */
  portalUrl: string;
  /** 允许调用 API 的来源 IP（客户后端出口），CIDR 列表 */
  allowedSourceCidrs: string[];
  /** 是否额外要求 AWS SigV4（IAM）签名。默认 false：API Key + 来源 IP 白名单 */
  requireSigV4?: boolean;
  /** requireSigV4=true 时允许调用的 IAM 主体 ARN；为空表示本账号内被授予 execute-api:Invoke 的任意主体 */
  invokePrincipalArns?: string[];
  /** 方案 -> IAM Identity Center 组名（组需事先在 Kiro 控制台绑定对应方案）；未配置的方案视为未启用 */
  planGroups: Partial<Record<PlanKey, string>>;
  /** 受保护的组：组内成员不允许通过 API 删除（例如管理员组） */
  protectedGroups?: string[];
  /** Lambda 日志（含审计日志）保留天数 */
  logRetentionDays?: number;
  /** API 级限流 */
  throttle?: { rateLimit: number; burstLimit: number };
  /** 每日调用配额（API Key 维度） */
  dailyQuota?: number;
  /** 是否开启 API Gateway 访问日志（需要账号已设置 API Gateway CloudWatch Logs 角色） */
  apiAccessLogs?: boolean;
  /** 统一打在所有资源上的标签 */
  tags?: Record<string, string>;
}

const CIDR_V4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/;
const CIDR_V6 = /^[0-9a-fA-F:]+\/(\d{1,3})$/;
const VALID_LOG_RETENTION = [1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653];

function fail(msg: string): never {
  throw new Error(`配置错误：${msg}`);
}

export function validateCidr(cidr: string): void {
  const v4 = CIDR_V4.exec(cidr);
  if (v4) {
    const octets = v4.slice(1, 5).map(Number);
    const prefix = Number(v4[5]);
    if (octets.some((o) => o > 255) || prefix > 32) fail(`非法 CIDR：${cidr}`);
    if (prefix === 0) fail(`禁止放开 0.0.0.0/0：${cidr}`);
    if (prefix < 8) fail(`CIDR 范围过大（/${prefix}）：${cidr}`);
    return;
  }
  const v6 = CIDR_V6.exec(cidr);
  if (v6) {
    const prefix = Number(v6[1]);
    if (prefix === 0) fail(`禁止放开 ::/0：${cidr}`);
    if (prefix > 128 || prefix < 16) fail(`IPv6 CIDR 前缀不合理：${cidr}`);
    return;
  }
  fail(`非法 CIDR：${cidr}`);
}

export function validateConfig(cfg: KiroApiConfig): KiroApiConfig {
  const required: (keyof KiroApiConfig)[] = [
    'stackName', 'account', 'region', 'vpcId', 'idcRegion', 'identityStoreId', 'portalUrl',
  ];
  for (const key of required) {
    if (!cfg[key] || typeof cfg[key] !== 'string') fail(`缺少 ${key}`);
  }
  if (!/^\d{12}$/.test(cfg.account)) fail(`account 必须是 12 位账号 ID：${cfg.account}`);
  if (!/^vpc-[0-9a-f]+$/.test(cfg.vpcId)) fail(`vpcId 格式不正确：${cfg.vpcId}`);
  if (!Array.isArray(cfg.subnetIds) || cfg.subnetIds.length === 0) fail('subnetIds 至少需要一个子网');
  for (const s of cfg.subnetIds) if (!/^subnet-[0-9a-f]+$/.test(s)) fail(`subnetId 格式不正确：${s}`);
  if (!/^d-[0-9a-f]{10}$/.test(cfg.identityStoreId)) fail(`identityStoreId 格式不正确：${cfg.identityStoreId}`);
  if (!/^https:\/\/[^\s/]+\.awsapps\.com\/start\/?$/.test(cfg.portalUrl) && !/^https:\/\/[^\s/]+\/start\/?$/.test(cfg.portalUrl)) {
    fail(`portalUrl 应形如 https://<alias>.awsapps.com/start：${cfg.portalUrl}`);
  }
  if (cfg.requireSigV4 !== undefined && typeof cfg.requireSigV4 !== 'boolean') fail('requireSigV4 必须是 true 或 false');
  if (!Array.isArray(cfg.allowedSourceCidrs) || cfg.allowedSourceCidrs.length === 0) {
    fail('allowedSourceCidrs 至少需要一个来源 CIDR（公网 API 必须限制来源 IP）');
  }
  cfg.allowedSourceCidrs.forEach(validateCidr);
  for (const arn of cfg.invokePrincipalArns ?? []) {
    if (!/^arn:aws(-cn)?:iam::\d{12}:(role|user)\/.+$/.test(arn)) fail(`invokePrincipalArns 含非法 ARN：${arn}`);
  }

  const groups = Object.entries(cfg.planGroups ?? {}).filter(([, v]) => !!v);
  if (groups.length === 0) fail('planGroups 至少需要配置一个方案');
  for (const [k] of groups) if (!PLAN_KEYS.includes(k as PlanKey)) fail(`planGroups 含未知方案 ${k}，可选：${PLAN_KEYS.join(', ')}`);
  const names = groups.map(([, v]) => v as string);
  if (new Set(names).size !== names.length) fail('planGroups 中不同方案不能映射到同一个组');
  for (const p of cfg.protectedGroups ?? []) if (names.includes(p)) fail(`方案组 ${p} 不能同时是受保护组`);

  if (cfg.logRetentionDays !== undefined && !VALID_LOG_RETENTION.includes(cfg.logRetentionDays)) {
    fail(`logRetentionDays 取值无效：${cfg.logRetentionDays}，可选：${VALID_LOG_RETENTION.join(',')}`);
  }
  if (cfg.throttle && (cfg.throttle.rateLimit <= 0 || cfg.throttle.burstLimit < cfg.throttle.rateLimit)) {
    fail('throttle 需满足 rateLimit > 0 且 burstLimit >= rateLimit');
  }
  return cfg;
}

export function loadConfig(name: string, baseDir: string = path.join(__dirname, '..', 'config')): KiroApiConfig {
  if (!/^[A-Za-z0-9_-]+$/.test(name)) fail(`配置名非法：${name}`);
  const file = path.join(baseDir, `${name}.json`);
  if (!fs.existsSync(file)) fail(`找不到配置文件 ${file}（用 -c config=<name> 指定 config/<name>.json）`);
  const raw = JSON.parse(fs.readFileSync(file, 'utf8')) as KiroApiConfig & { $comment?: unknown };
  delete raw.$comment;
  return validateConfig(raw);
}
