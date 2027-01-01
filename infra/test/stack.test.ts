import { App, Validations, aws_sqs as sqs } from 'aws-cdk-lib';
import { Match, Template } from 'aws-cdk-lib/assertions';
import { AwsSolutionsChecks } from 'cdk-nag';
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ENVIRONMENTS, prefix } from '../lib/config.js';
import { InsightsStack } from '../lib/insights-stack.js';

const config = ENVIRONMENTS.dev;
const stack = new InsightsStack(new App(), prefix('dev'), {
  envName: 'dev', config, env: { account: config.account, region: config.region },
});
const template = Template.fromStack(stack);
const statements = Object.values(template.findResources('AWS::IAM::Policy'))
  .flatMap((policy) => policy.Properties.PolicyDocument.Statement as Array<Record<string, unknown>>);
const flat = (value: unknown) => JSON.stringify(value);

test('the export bucket is private, encrypted, versioned, TLS-only and expires old exports', () => {
  template.hasResourceProperties('AWS::S3::Bucket', {
    PublicAccessBlockConfiguration: { BlockPublicAcls: true, BlockPublicPolicy: true, IgnorePublicAcls: true, RestrictPublicBuckets: true },
    BucketEncryption: Match.anyValue(),
    VersioningConfiguration: { Status: 'Enabled' },
    LifecycleConfiguration: { Rules: Match.arrayWith([Match.objectLike({ ExpirationInDays: 400 })]) },
  });
  const policies = flat(template.findResources('AWS::S3::BucketPolicy'));
  assert.match(policies, /aws:SecureTransport/);
});

test('there is no public way in: no API Gateway, no function URL, no public principal', () => {
  template.resourceCountIs('AWS::ApiGateway::RestApi', 0);
  template.resourceCountIs('AWS::ApiGatewayV2::Api', 0);
  template.resourceCountIs('AWS::Lambda::Url', 0);
  assert.doesNotMatch(flat(template.findResources('AWS::Lambda::Permission')), /"Principal":"\*"/);
});

test('only the worker may call Bedrock, and only the two named models and one guardrail', () => {
  const bedrock = statements.filter((statement) => flat(statement.Action).includes('bedrock:'));
  assert.equal(bedrock.length, 2);
  const resources = flat(bedrock.map((statement) => statement.Resource));
  assert.match(resources, /claude-opus-5-6/);
  assert.match(resources, /claude-haiku-5-5/);
  assert.doesNotMatch(resources, /nova/);                // the judge is for evals, not for the deployed run
  assert.doesNotMatch(resources, /foundation-model\/\*/); // never "any model"
  assert.doesNotMatch(flat(bedrock.map((statement) => statement.Action)), /bedrock:\*/);
  const holders = Object.values(template.findResources('AWS::IAM::Policy'))
    .filter((policy) => flat(policy).includes('bedrock:'));
  assert.equal(holders.length, 1);
  assert.match(flat(holders[0].Properties.Roles), /WorkerRole/);
});

test('no statement grants every action or every resource', () => {
  for (const statement of statements) {
    assert.notEqual(statement.Resource, '*', flat(statement));
    assert.doesNotMatch(flat(statement.Action), /"\*"|:\*"/, flat(statement));
  }
});

test('functions read exports but cannot write or delete them, and no function can scan or delete the table', () => {
  const actions = flat(statements.map((statement) => statement.Action));
  assert.doesNotMatch(actions, /s3:Put|s3:Delete/);
  for (const statement of statements.filter((item) => flat(item.Action).includes('s3:ListBucket'))) {
    assert.match(flat(statement.Condition), /exports\/v1\/\*/);
  }
  assert.doesNotMatch(actions, /dynamodb:Scan|dynamodb:DeleteItem|dynamodb:BatchWrite/);
  const reads = statements.filter((statement) => flat(statement.Action).includes('s3:GetObject'));
  assert.ok(reads.length >= 1);
  for (const statement of reads) assert.match(flat(statement.Resource), /exports\/v1\/\*/);
});

test('the queue caps how many agents run at once and parks a run after two failures', () => {
  template.hasResourceProperties('AWS::Lambda::EventSourceMapping', {
    BatchSize: 1, ScalingConfig: { MaximumConcurrency: config.maxConcurrentRuns },
  });
  template.hasResourceProperties('AWS::SQS::Queue', {
    QueueName: 'bladebook-insights-dev-runs', VisibilityTimeout: 900,
    RedrivePolicy: Match.objectLike({ maxReceiveCount: 2 }),
  });
});

test('the run starts monthly on the 1st, and failures raise alarms', () => {
  template.hasResourceProperties('AWS::Scheduler::Schedule', {
    ScheduleExpression: 'cron(0 7 1 * ? *)', ScheduleExpressionTimezone: 'America/Chicago',
  });
  template.resourceCountIs('AWS::CloudWatch::Alarm', 3);
});

test('the names BladeBook relies on are fixed', () => {
  template.hasResourceProperties('AWS::Lambda::Function', { FunctionName: 'bladebook-insights-dev-api' });
  template.hasResourceProperties('AWS::S3::Bucket', { BucketName: 'bladebook-insights-dev-exports-793581837527' });
});

test('the guardrail blocks prompt attacks and masks contact details', () => {
  template.hasResourceProperties('AWS::Bedrock::Guardrail', {
    ContentPolicyConfig: { FiltersConfig: [Match.objectLike({ Type: 'PROMPT_ATTACK', InputStrength: 'HIGH' })] },
    SensitiveInformationPolicyConfig: {
      PiiEntitiesConfig: Match.arrayWith([Match.objectLike({ Type: 'EMAIL', Action: 'ANONYMIZE' })]),
    },
  });
});

// The same checks bin/insights.ts registers, so a finding fails here and not only at deploy.
function checked(change: (stack: InsightsStack) => void = () => {}): App {
  const app = new App();
  change(new InsightsStack(app, prefix('dev'), {
    envName: 'dev', config, env: { account: config.account, region: config.region },
  }));
  Validations.of(app).addPlugins(new AwsSolutionsChecks(app, { verbose: true }));
  return app;
}

test('the stack passes cdk-nag with every finding fixed or explained', () => {
  checked().synth();
});

test('a cdk-nag finding nobody has explained stops the synth', () => {
  const app = checked((stack) => new sqs.Queue(stack, 'Unexplained'));
  assert.throws(() => app.synth(), /Validation failed/);
});
