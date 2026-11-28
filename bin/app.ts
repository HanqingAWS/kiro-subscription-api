#!/usr/bin/env node
// Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
// SPDX-License-Identifier: Apache-2.0
import { App, Aspects } from 'aws-cdk-lib';
import { AwsSolutionsChecks } from 'cdk-nag';
import { loadConfig } from '../lib/config';
import { KiroSubscriptionStack } from '../lib/kiro-subscription-stack';

const app = new App();
const configName: string = app.node.tryGetContext('config') ?? 'test';
const config = loadConfig(configName);

new KiroSubscriptionStack(app, config.stackName, {
  stackName: config.stackName,
  env: { account: config.account, region: config.region },
  description: 'kiro-subscription-api: Kiro account provisioning API (API Gateway + Lambda + IAM Identity Center group mapping)',
  config,
});

if (app.node.tryGetContext('nag') !== 'false') {
  Aspects.of(app).add(new AwsSolutionsChecks({ verbose: true }));
}
