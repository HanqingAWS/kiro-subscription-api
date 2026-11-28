// Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
// SPDX-License-Identifier: Apache-2.0
import * as path from 'path';
import { CfnOutput, Duration, RemovalPolicy, Stack, StackProps, Tags } from 'aws-cdk-lib';
import * as apigw from 'aws-cdk-lib/aws-apigateway';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import { NagSuppressions } from 'cdk-nag';
import { Construct } from 'constructs';
import { KiroApiConfig } from './config';

export interface KiroSubscriptionStackProps extends StackProps {
  config: KiroApiConfig;
}

interface GatewayResponseDef {
  type: apigw.ResponseType;
  code: string;
  message: string;
  /** 附带网关原始错误信息。多行或回显签名规范串的类型必须关闭（$context.error.messageString 不做 JSON 转义）。 */
  rawDetail?: boolean;
  /** 附带调用方来源 IP，便于对照白名单排查。 */
  sourceIp?: boolean;
}

/** 网关层错误（IP 拒绝、API Key 无效、限流等）统一返回与 Lambda 相同结构的中文 JSON。 */
function gatewayResponses(requireSigV4: boolean): GatewayResponseDef[] {
  return [
    {
      type: apigw.ResponseType.MISSING_AUTHENTICATION_TOKEN,
      code: requireSigV4 ? 'MISSING_AUTHENTICATION' : 'NOT_FOUND',
      message: requireSigV4 ? '请求缺少 AWS SigV4 签名，或请求的路径/方法不存在。' : '请求的路径或方法不存在。',
    },
    { type: apigw.ResponseType.INVALID_SIGNATURE, code: 'INVALID_SIGNATURE', message: 'SigV4 签名无效，请检查 Access Key、区域和服务名（execute-api）。', rawDetail: false },
    { type: apigw.ResponseType.EXPIRED_TOKEN, code: 'EXPIRED_TOKEN', message: '调用方的临时凭证已过期，请刷新凭证后重试。' },
    {
      type: apigw.ResponseType.ACCESS_DENIED,
      code: 'ACCESS_DENIED',
      message: requireSigV4 ? '拒绝访问：调用方 IAM 身份未被授权，或来源 IP 不在白名单中。' : '拒绝访问：来源 IP 不在白名单中。',
      sourceIp: true,
    },
    { type: apigw.ResponseType.INVALID_API_KEY, code: 'INVALID_API_KEY', message: '缺少或无效的 API Key（请求头 x-api-key）。' },
    { type: apigw.ResponseType.UNAUTHORIZED, code: 'UNAUTHORIZED', message: '未通过身份认证。' },
    { type: apigw.ResponseType.THROTTLED, code: 'THROTTLED', message: '请求过于频繁，请稍后重试。' },
    { type: apigw.ResponseType.QUOTA_EXCEEDED, code: 'QUOTA_EXCEEDED', message: '已超出调用配额，请联系管理员。' },
    { type: apigw.ResponseType.BAD_REQUEST_PARAMETERS, code: 'INVALID_PARAMETER', message: '缺少必填查询参数 email（员工邮箱）。' },
    { type: apigw.ResponseType.BAD_REQUEST_BODY, code: 'INVALID_PARAMETER', message: '请求体格式不正确。' },
    { type: apigw.ResponseType.REQUEST_TOO_LARGE, code: 'REQUEST_TOO_LARGE', message: '请求体过大。' },
    { type: apigw.ResponseType.INTEGRATION_FAILURE, code: 'BACKEND_ERROR', message: '后端处理失败，请稍后重试。' },
    { type: apigw.ResponseType.INTEGRATION_TIMEOUT, code: 'BACKEND_TIMEOUT', message: '后端处理超时，请稍后用查询接口确认结果后再重试。' },
    { type: apigw.ResponseType.DEFAULT_4XX, code: 'CLIENT_ERROR', message: '请求无效。', rawDetail: false },
    { type: apigw.ResponseType.DEFAULT_5XX, code: 'GATEWAY_ERROR', message: '网关错误，请稍后重试。', rawDetail: false },
  ];
}

export class KiroSubscriptionStack extends Stack {
  constructor(scope: Construct, id: string, props: KiroSubscriptionStackProps) {
    super(scope, id, props);
    const cfg = props.config;
    const requireSigV4 = cfg.requireSigV4 === true;
    const throttle = cfg.throttle ?? { rateLimit: 5, burstLimit: 10 };

    for (const [k, v] of Object.entries({ project: 'kiro-subscription-api', ...(cfg.tags ?? {}) })) {
      Tags.of(this).add(k, v);
    }

    // ------------------------------------------------------------ 网络（复用已有 VPC/子网）
    const vpc = ec2.Vpc.fromLookup(this, 'Vpc', { vpcId: cfg.vpcId });
    const subnets = cfg.subnetIds.map((id) => ec2.Subnet.fromSubnetId(this, `Subnet-${id}`, id));
    const fnSg = new ec2.SecurityGroup(this, 'FunctionSg', {
      vpc,
      description: 'Kiro subscription API Lambda - no inbound, HTTPS outbound only',
      allowAllOutbound: false,
    });
    fnSg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(443), 'HTTPS to AWS APIs (identitystore) via NAT or VPC endpoint');

    // ------------------------------------------------------------ Lambda
    const logGroup = new logs.LogGroup(this, 'FunctionLogs', {
      retention: (cfg.logRetentionDays ?? 365) as logs.RetentionDays,
      removalPolicy: RemovalPolicy.RETAIN,
    });

    const role = new iam.Role(this, 'FunctionRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Kiro subscription API Lambda: least-privilege identitystore access to one identity store',
    });
    role.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName('service-role/AWSLambdaVPCAccessExecutionRole'));

    const storeArn = `arn:${this.partition}:identitystore::${this.account}:identitystore/${cfg.identityStoreId}`;
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IdentityStoreUsersAndGroups',
        actions: [
          'identitystore:GetUserId',
          'identitystore:DescribeUser',
          'identitystore:CreateUser',
          'identitystore:DeleteUser',
          'identitystore:GetGroupId',
          'identitystore:CreateGroupMembership',
          'identitystore:DeleteGroupMembership',
          'identitystore:ListGroupMembershipsForMember',
        ],
        resources: [
          storeArn,
          `arn:${this.partition}:identitystore:::user/*`,
          `arn:${this.partition}:identitystore:::group/*`,
          `arn:${this.partition}:identitystore:::membership/*`,
        ],
      }),
    );
    // IAM Identity Center 目录对每个 identitystore 操作同时校验对应的 sso-directory 动作（见 Service Authorization Reference）
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'SsoDirectoryCounterparts',
        actions: [
          'sso-directory:GetUserId',
          'sso-directory:DescribeUser',
          'sso-directory:DescribeUsers',
          'sso-directory:CreateUser',
          'sso-directory:DeleteUser',
          'sso-directory:GetGroupId',
          'sso-directory:AddMemberToGroup',
          'sso-directory:RemoveMemberFromGroup',
          'sso-directory:ListGroupsForMember',
          'sso-directory:ListGroupsForUser',
        ],
        resources: ['*'],
      }),
    );

    const fn = new lambda.Function(this, 'Function', {
      description: 'Kiro subscription API: create/get/delete IAM Identity Center users mapped to Kiro plan groups',
      runtime: lambda.Runtime.PYTHON_3_14,
      architecture: lambda.Architecture.ARM_64,
      handler: 'app.handler.lambda_handler',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', 'lambda'), { exclude: ['**/__pycache__', '**/*.pyc'] }),
      memorySize: 256,
      timeout: Duration.seconds(25),
      role,
      vpc,
      vpcSubnets: { subnets },
      securityGroups: [fnSg],
      logGroup,
      environment: {
        IDC_REGION: cfg.idcRegion,
        IDENTITY_STORE_ID: cfg.identityStoreId,
        PORTAL_URL: cfg.portalUrl,
        PLAN_GROUPS: JSON.stringify(cfg.planGroups),
        PROTECTED_GROUPS: JSON.stringify(cfg.protectedGroups ?? []),
        GROUP_CACHE_TTL_SECONDS: '300',
        LOG_LEVEL: 'INFO',
      },
    });

    // ------------------------------------------------------------ API Gateway（公网 Regional REST API）
    // 默认：API Key + 来源 IP 白名单（资源策略对白名单以外的 IP 显式拒绝）。
    // requireSigV4=true 时额外要求 AWS SigV4（IAM）签名，并只允许 invokePrincipalArns 中的 IAM 身份。
    const sourceIpCondition = { 'aws:SourceIp': cfg.allowedSourceCidrs };
    const allowStatement = requireSigV4
      ? new iam.PolicyStatement({
          sid: 'AllowSignedCallers',
          effect: iam.Effect.ALLOW,
          principals: cfg.invokePrincipalArns?.length
            ? cfg.invokePrincipalArns.map((arn) => new iam.ArnPrincipal(arn))
            : [new iam.AccountPrincipal(this.account)],
          actions: ['execute-api:Invoke'],
          resources: ['execute-api:/*'],
        })
      : new iam.PolicyStatement({
          sid: 'AllowAllowlistedSourceIps',
          effect: iam.Effect.ALLOW,
          principals: [new iam.AnyPrincipal()],
          actions: ['execute-api:Invoke'],
          resources: ['execute-api:/*'],
          conditions: { IpAddress: sourceIpCondition },
        });
    const resourcePolicy = new iam.PolicyDocument({
      statements: [
        allowStatement,
        new iam.PolicyStatement({
          sid: 'DenyOutsideSourceAllowlist',
          effect: iam.Effect.DENY,
          principals: [new iam.AnyPrincipal()],
          actions: ['execute-api:Invoke'],
          resources: ['execute-api:/*'],
          conditions: { NotIpAddress: sourceIpCondition },
        }),
      ],
    });

    let accessLogs: Partial<apigw.StageOptions> = {};
    if (cfg.apiAccessLogs) {
      const apiLogGroup = new logs.LogGroup(this, 'ApiAccessLogs', {
        retention: (cfg.logRetentionDays ?? 365) as logs.RetentionDays,
        removalPolicy: RemovalPolicy.RETAIN,
      });
      accessLogs = {
        accessLogDestination: new apigw.LogGroupLogDestination(apiLogGroup),
        accessLogFormat: apigw.AccessLogFormat.jsonWithStandardFields({
          caller: true, httpMethod: true, ip: true, protocol: true, requestTime: true,
          resourcePath: true, responseLength: true, status: true, user: true,
        }),
      };
    }

    const api = new apigw.RestApi(this, 'Api', {
      restApiName: `${cfg.stackName}`,
      description: requireSigV4
        ? 'Kiro subscription API (IAM SigV4 + API key + source IP allowlist)'
        : 'Kiro subscription API (API key + source IP allowlist)',
      endpointConfiguration: { types: [apigw.EndpointType.REGIONAL] },
      cloudWatchRole: false,
      policy: resourcePolicy,
      defaultMethodOptions: {
        authorizationType: requireSigV4 ? apigw.AuthorizationType.IAM : apigw.AuthorizationType.NONE,
        apiKeyRequired: true,
      },
      deployOptions: {
        stageName: 'v1',
        throttlingRateLimit: throttle.rateLimit,
        throttlingBurstLimit: throttle.burstLimit,
        metricsEnabled: true,
        tracingEnabled: false,
        ...accessLogs,
      },
    });

    const responses = gatewayResponses(requireSigV4);
    // 资源策略、认证方式、网关响应变化时必须重新部署 Stage 才会生效：把它们纳入 Deployment 指纹
    api.latestDeployment?.addToLogicalId({
      requireSigV4,
      allowedSourceCidrs: cfg.allowedSourceCidrs,
      invokePrincipalArns: cfg.invokePrincipalArns ?? [],
      gatewayResponses: responses.map((g) => `${g.code}|${g.message}|${g.rawDetail ?? true}|${g.sourceIp ?? false}`),
    });

    for (const gr of responses) {
      const fields: string[] = [];
      if (gr.rawDetail !== false) fields.push('"detail":$context.error.messageString');
      if (gr.sourceIp) fields.push('"sourceIp":"$context.identity.sourceIp"');
      const template = JSON.stringify({ success: false, code: gr.code, message: gr.message })
        .replace(/}$/, `,"data":{${fields.join(',')}},"requestId":"$context.requestId"}`);
      api.addGatewayResponse(`Gw${gr.type.responseType}`, {
        type: gr.type,
        responseHeaders: { 'Content-Type': "'application/json; charset=utf-8'" },
        templates: { 'application/json': template },
      });
    }

    const validator = api.addRequestValidator('BasicValidator', { validateRequestParameters: true, validateRequestBody: true });
    const integration = new apigw.LambdaIntegration(fn, { proxy: true });
    const users = api.root.addResource('users');
    users.addMethod('POST', integration);
    users.addMethod('GET', integration, { requestParameters: { 'method.request.querystring.email': true }, requestValidator: validator });
    users.addMethod('DELETE', integration, {
      requestParameters: { 'method.request.querystring.email': true, 'method.request.querystring.requestId': false },
      requestValidator: validator,
    });

    // ------------------------------------------------------------ API Key + 用量计划
    const apiKey = api.addApiKey('ApiKey', { apiKeyName: `${cfg.stackName}-key`, description: 'Kiro subscription API key' });
    const plan = api.addUsagePlan('UsagePlan', {
      name: `${cfg.stackName}-plan`,
      throttle: { rateLimit: throttle.rateLimit, burstLimit: throttle.burstLimit },
      quota: { limit: cfg.dailyQuota ?? 2000, period: apigw.Period.DAY },
    });
    plan.addApiKey(apiKey);
    plan.addApiStage({ stage: api.deploymentStage });

    new CfnOutput(this, 'UsersEndpoint', { value: `${api.url}users`, description: 'POST/GET/DELETE 接口地址' });
    new CfnOutput(this, 'ApiKeyId', { value: apiKey.keyId, description: 'API Key ID（用 get-api-key --include-value 取值）' });
    new CfnOutput(this, 'GetApiKeyCommand', {
      value: `aws apigateway get-api-key --api-key ${apiKey.keyId} --include-value --query value --output text --region ${this.region}`,
    });
    new CfnOutput(this, 'AuthMode', { value: requireSigV4 ? 'SIGV4_AND_API_KEY' : 'API_KEY', description: '接口认证方式' });
    new CfnOutput(this, 'FunctionName', { value: fn.functionName });
    new CfnOutput(this, 'FunctionLogGroup', { value: logGroup.logGroupName, description: '审计日志：filter audit = "kiro-subscription-api"' });

    // ------------------------------------------------------------ SigV4 模式下给调用方使用的最小权限策略
    if (requireSigV4) {
      const invokePolicy = new iam.ManagedPolicy(this, 'InvokePolicy', {
        description: 'Attach to the customer backend IAM principal that calls the Kiro subscription API',
        statements: [
          new iam.PolicyStatement({
            actions: ['execute-api:Invoke'],
            resources: [api.arnForExecuteApi('*', '/users', 'v1')],
          }),
        ],
      });
      new CfnOutput(this, 'InvokePolicyArn', { value: invokePolicy.managedPolicyArn, description: '附加给调用方 IAM 身份' });
      NagSuppressions.addResourceSuppressions(invokePolicy, [
        { id: 'AwsSolutions-IAM5', reason: '只允许调用本 API 的 /users 资源；通配符仅覆盖 HTTP 方法（POST/GET/DELETE）。' },
      ]);
    }

    // ------------------------------------------------------------ cdk-nag 说明
    NagSuppressions.addResourceSuppressions(fn, [
      { id: 'AwsSolutions-L1', reason: 'python3.14 是当前 Lambda API 支持的最新 Python 运行时（cdk-nag 按 CDK 枚举判断为 3.15）。' },
    ]);
    NagSuppressions.addResourceSuppressions(
      role,
      [
        { id: 'AwsSolutions-IAM4', reason: 'AWSLambdaVPCAccessExecutionRole 是 VPC 内 Lambda 写日志和管理 ENI 的 AWS 托管基线策略。' },
        {
          id: 'AwsSolutions-IAM5',
          reason:
            'identitystore 用户/组/成员关系 ID 运行时才确定，资源限定在单个 Identity Store；sso-directory 动作不支持资源级权限。允许操作的组由应用层配置白名单控制。',
        },
      ],
      true,
    );
    NagSuppressions.addResourceSuppressions(
      api,
      [
        { id: 'AwsSolutions-APIG3', reason: '已通过资源策略做来源 IP 白名单 + API Key；WAF 作为可选增强。' },
        {
          id: 'AwsSolutions-COG4',
          reason: requireSigV4 ? '服务间调用使用 AWS_IAM（SigV4）认证，不使用 Cognito 用户池。' : '按客户决定使用 API Key + 来源 IP 白名单，不使用 Cognito 用户池。',
        },
        ...(requireSigV4
          ? []
          : [
              {
                id: 'AwsSolutions-APIG4',
                reason: '按客户决定使用 API Key + 来源 IP 白名单（资源策略显式拒绝白名单以外的 IP）；需要更强认证时设置 requireSigV4=true 启用 IAM 签名。',
              },
            ]),
        ...(cfg.apiAccessLogs
          ? []
          : [
              { id: 'AwsSolutions-APIG1', reason: '访问日志可通过 apiAccessLogs 开启（需账号已配置 API Gateway CloudWatch 角色）；审计日志已由 Lambda 写入 CloudWatch Logs。' },
            ]),
        { id: 'AwsSolutions-APIG6', reason: '不开启执行日志以免记录请求体中的个人信息；审计日志由 Lambda 结构化输出。' },
      ],
      true,
    );
  }
}
