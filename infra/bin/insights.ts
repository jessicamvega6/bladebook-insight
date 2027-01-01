import { App, Validations } from 'aws-cdk-lib';
import { AwsSolutionsChecks } from 'cdk-nag';
import { ENVIRONMENTS, prefix } from '../lib/config.js';
import { InsightsStack } from '../lib/insights-stack.js';

const app = new App();
const envName = app.node.tryGetContext('env') ?? 'dev';
const config = ENVIRONMENTS[envName];
if (!config) throw new Error(`Unknown environment "${envName}"`);

new InsightsStack(app, prefix(envName), {
  envName,
  config,
  alarmEmail: app.node.tryGetContext('alarmEmail'),
  env: { account: config.account, region: config.region },
  description: 'Monthly insights agent for BladeBook coaches',
});

// cdk-nag fails the synth on any security finding that has not been fixed or explained.
Validations.of(app).addPlugins(new AwsSolutionsChecks(app, { verbose: true }));
