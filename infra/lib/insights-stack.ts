import {
  Duration, RemovalPolicy, Stack, StackProps, CfnOutput, Validations,
  aws_bedrock as bedrock, aws_cloudwatch as cloudwatch, aws_cloudwatch_actions as actions,
  aws_dynamodb as dynamodb, aws_iam as iam, aws_lambda as lambda, aws_lambda_event_sources as sources,
  aws_logs as logs, aws_s3 as s3, aws_scheduler as scheduler, aws_sns as sns,
  aws_sns_subscriptions as subscriptions, aws_sqs as sqs,
} from 'aws-cdk-lib';
import { Construct } from 'constructs';
import { execFileSync } from 'node:child_process';
import * as path from 'node:path';
import { EnvConfig, apiFunctionName, exportBucketName, prefix } from './config.js';

export interface InsightsStackProps extends StackProps {
  readonly envName: string;
  readonly config: EnvConfig;
  readonly alarmEmail?: string;
}

const WORKER_TIMEOUT = Duration.minutes(10);

// The commit being deployed, stored on every run record so a run can be traced to the code that made it.
// "-dirty" means files had uncommitted changes. INSIGHTS_GIT_COMMIT overrides it, for a build with no git.
function gitCommit(): string {
  if (process.env.INSIGHTS_GIT_COMMIT) return process.env.INSIGHTS_GIT_COMMIT;
  const git = (...args: string[]) =>
    execFileSync('git', args, { cwd: import.meta.dirname, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  try {
    const head = git('rev-parse', '--short=12', 'HEAD');
    return head + (git('status', '--porcelain', '--untracked-files=no') ? '-dirty' : '');
  } catch {
    return 'unknown';
  }
}

export class InsightsStack extends Stack {
  constructor(scope: Construct, id: string, props: InsightsStackProps) {
    super(scope, id, props);
    const { config, envName } = props;
    const name = prefix(envName);
    const removalPolicy = config.retainData ? RemovalPolicy.RETAIN : RemovalPolicy.DESTROY;

    // ---- Storage -------------------------------------------------------------------------
    // The inbox for BladeBook's monthly export. BladeBook may only write under exports/v1/;
    // this service may only read there. Nothing is public and nothing travels without TLS.
    const exportsBucket = new s3.Bucket(this, 'Exports', {
      bucketName: exportBucketName(envName, config.account),
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      enforceSSL: true,
      versioned: true,
      // The agent reads three months back; nothing older than 13 months is kept.
      lifecycleRules: [{ expiration: Duration.days(400), noncurrentVersionExpiration: Duration.days(30) }],
      removalPolicy,
      autoDeleteObjects: !config.retainData,
    });

    const table = new dynamodb.Table(this, 'Table', {
      tableName: name,
      partitionKey: { name: 'PK', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'SK', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      deletionProtection: config.retainData,
      removalPolicy,
    });

    // ---- Queue: one message per coach ------------------------------------------------------
    const deadLetters = new sqs.Queue(this, 'DeadLetters', {
      queueName: `${name}-runs-dead`,
      encryption: sqs.QueueEncryption.SQS_MANAGED,
      enforceSSL: true,
      retentionPeriod: Duration.days(14),
    });
    const queue = new sqs.Queue(this, 'Runs', {
      queueName: `${name}-runs`,
      encryption: sqs.QueueEncryption.SQS_MANAGED,
      enforceSSL: true,
      // Longer than the worker can run, or a slow run would be handed to a second worker.
      visibilityTimeout: Duration.minutes(WORKER_TIMEOUT.toMinutes() + 5),
      // Two tries, then the message is parked for a person to look at.
      deadLetterQueue: { queue: deadLetters, maxReceiveCount: 2 },
    });

    // ---- Bedrock guardrail -----------------------------------------------------------------
    const guardrail = new bedrock.CfnGuardrail(this, 'Guardrail', {
      name: `${name}-guardrail`,
      description: 'Blocks prompt attacks on the way in and masks contact details on the way out',
      blockedInputMessaging: 'Blocked by the insights guardrail.',
      blockedOutputsMessaging: 'Blocked by the insights guardrail.',
      contentPolicyConfig: {
        filtersConfig: [{ type: 'PROMPT_ATTACK', inputStrength: 'HIGH', outputStrength: 'NONE' }],
      },
      sensitiveInformationPolicyConfig: {
        piiEntitiesConfig: ['EMAIL', 'PHONE', 'ADDRESS', 'US_SOCIAL_SECURITY_NUMBER', 'CREDIT_DEBIT_CARD_NUMBER']
          .map((type) => ({ type, action: 'ANONYMIZE' })),
      },
    });
    const guardrailVersion = new bedrock.CfnGuardrailVersion(this, 'GuardrailVersion', {
      guardrailIdentifier: guardrail.attrGuardrailId,
      description: 'v1',
    });

    // ---- Functions -------------------------------------------------------------------------
    const code = lambda.Code.fromAsset(path.join(import.meta.dirname, '..', '.build', 'lambda'));
    const environment = {
      INSIGHTS_TABLE: table.tableName,
      INSIGHTS_EXPORT_BUCKET: exportsBucket.bucketName,
      INSIGHTS_QUEUE_URL: queue.queueUrl,
      INSIGHTS_ANALYST_MODEL: config.models.analyst,
      INSIGHTS_CHECKER_MODEL: config.models.checker,
      INSIGHTS_JUDGE_MODEL: config.models.judge,
      INSIGHTS_GUARDRAIL_ID: guardrail.attrGuardrailId,
      INSIGHTS_GUARDRAIL_VERSION: guardrailVersion.attrVersion,
      INSIGHTS_GIT_COMMIT: gitCommit(),
    };
    const fn = (id: string, handler: string, description: string, extra: Partial<lambda.FunctionProps> = {}) => {
      // Each function has its own role, holding only what that function needs.
      const role = new iam.Role(this, `${id}Role`, { assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com') });
      const logGroup = new logs.LogGroup(this, `${id}Logs`, {
        logGroupName: `/aws/lambda/${name}-${id.toLowerCase()}`,
        retention: logs.RetentionDays.THREE_MONTHS,
        removalPolicy,
      });
      logGroup.grantWrite(role);
      return new lambda.Function(this, id, {
        functionName: `${name}-${id.toLowerCase()}`,
        description,
        runtime: lambda.Runtime.PYTHON_3_13,
        architecture: lambda.Architecture.ARM_64,
        handler: `bladebook_insights.controller.${handler}.lambda_handler`,
        code, role, logGroup, environment,
        memorySize: 512,
        timeout: Duration.seconds(15),
        ...extra,
      });
    };

    const api = fn('Api', 'api_handler', 'Lists insights and records the checkbox and dismiss; invoked by BladeBook', {
      functionName: apiFunctionName(envName),
    });
    const dispatcher = fn('Dispatcher', 'dispatch_handler', 'Queues one monthly run per coach', {
      timeout: Duration.minutes(1),
    });
    const worker = fn('Worker', 'worker_handler', 'Runs the insights agent for one coach', {
      memorySize: 1024,
      timeout: WORKER_TIMEOUT,
    });
    worker.addEventSource(new sources.SqsEventSource(queue, {
      batchSize: 1,
      // The spend ceiling: at most this many agents talk to Bedrock at the same moment.
      maxConcurrency: config.maxConcurrentRuns,
    }));

    // ---- Permissions: named actions on named resources ----------------------------------------
    const exportObjects = exportsBucket.arnForObjects('exports/v1/*');
    for (const reader of [dispatcher, worker]) {
      reader.addToRolePolicy(new iam.PolicyStatement({ actions: ['s3:GetObject'], resources: [exportObjects] }));
      // Easy to miss: without ListBucket, S3 answers "access denied" for a month that has no
      // export, not "not found", and the run would crash instead of using the months it has.
      reader.addToRolePolicy(new iam.PolicyStatement({
        actions: ['s3:ListBucket'],
        resources: [exportsBucket.bucketArn],
        conditions: { StringLike: { 's3:prefix': 'exports/v1/*' } },
      }));
    }
    queue.grantSendMessages(dispatcher);
    const items = ['dynamodb:GetItem', 'dynamodb:Query', 'dynamodb:PutItem'];
    api.addToRolePolicy(new iam.PolicyStatement({ actions: items, resources: [table.tableArn] }));
    worker.addToRolePolicy(new iam.PolicyStatement({ actions: items, resources: [table.tableArn] }));

    // Only the two models the run uses, and only this guardrail. The judge model is used by
    // the eval runner from a developer's machine, never by a deployed function.
    const profiles = [config.models.analyst, config.models.checker];
    // A cross-region profile forwards to the model in whichever US region has room, so the region
    // is a wildcard. The trailing one covers the suffixes Bedrock puts after a model id.
    const foundationModelArns = profiles.map(
      (profile) => `arn:aws:bedrock:*::foundation-model/${profile.replace(/^(us|global)\./, '')}*`,
    );
    const modelArns = [
      ...profiles.map((profile) => `arn:aws:bedrock:${this.region}:${this.account}:inference-profile/${profile}`),
      ...foundationModelArns,
    ];
    worker.addToRolePolicy(new iam.PolicyStatement({
      actions: ['bedrock:InvokeModel', 'bedrock:InvokeModelWithResponseStream'],
      resources: modelArns,
    }));
    worker.addToRolePolicy(new iam.PolicyStatement({
      actions: ['bedrock:ApplyGuardrail'],
      resources: [guardrail.attrGuardrailArn],
    }));

    // ---- The monthly schedule ----------------------------------------------------------------
    const scheduleDeadLetters = new sqs.Queue(this, 'ScheduleDeadLetters', {
      queueName: `${name}-schedule-dead`,
      encryption: sqs.QueueEncryption.SQS_MANAGED,
      enforceSSL: true,
      retentionPeriod: Duration.days(14),
    });
    const schedulerRole = new iam.Role(this, 'SchedulerRole', {
      assumedBy: new iam.ServicePrincipal('scheduler.amazonaws.com', {
        conditions: { StringEquals: { 'aws:SourceAccount': this.account } },
      }),
    });
    dispatcher.grantInvoke(schedulerRole);
    scheduleDeadLetters.grantSendMessages(schedulerRole);
    new scheduler.CfnSchedule(this, 'Monthly', {
      name: `${name}-monthly`,
      description: 'Starts the monthly insights check on the 1st',
      scheduleExpression: `cron(0 ${config.scheduleHour} 1 * ? *)`,
      scheduleExpressionTimezone: config.scheduleTimezone,
      flexibleTimeWindow: { mode: 'OFF' },
      target: {
        arn: dispatcher.functionArn,
        roleArn: schedulerRole.roleArn,
        input: '{}',
        // If BladeBook's export is late the dispatcher fails; try again for up to six hours.
        retryPolicy: { maximumRetryAttempts: 6, maximumEventAgeInSeconds: 6 * 3600 },
        deadLetterConfig: { arn: scheduleDeadLetters.queueArn },
      },
    });

    // ---- Alarms ------------------------------------------------------------------------------
    const alarms = new sns.Topic(this, 'Alarms', { topicName: `${name}-alarms`, enforceSSL: true });
    if (props.alarmEmail) alarms.addSubscription(new subscriptions.EmailSubscription(props.alarmEmail));
    const alarm = (id: string, description: string, metric: cloudwatch.IMetric) =>
      new cloudwatch.Alarm(this, id, {
        alarmName: `${name}-${id}`,
        alarmDescription: description,
        metric,
        threshold: 1,
        evaluationPeriods: 1,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      }).addAlarmAction(new actions.SnsAction(alarms));
    const five = { period: Duration.minutes(5), statistic: 'Maximum' };
    alarm('runs-dead', 'A coach\'s monthly run failed twice and was parked',
      deadLetters.metricApproximateNumberOfMessagesVisible(five));
    alarm('schedule-dead', 'The monthly start never succeeded (is the export missing?)',
      scheduleDeadLetters.metricApproximateNumberOfMessagesVisible(five));
    alarm('api-errors', 'The API BladeBook calls is failing', api.metricErrors({ period: Duration.minutes(5) }));

    new CfnOutput(this, 'ExportBucket', { value: exportsBucket.bucketName });
    new CfnOutput(this, 'ApiFunction', { value: api.functionName });
    new CfnOutput(this, 'DispatcherFunction', { value: dispatcher.functionName });
    new CfnOutput(this, 'RunsQueue', { value: queue.queueUrl });
    new CfnOutput(this, 'GuardrailId', { value: guardrail.attrGuardrailId });

    // ---- cdk-nag findings that are decisions, each with its reason -------------------------------
    Validations.of(exportsBucket).acknowledge({
      id: 'AwsSolutions-S1',
      reason: 'No server access log: the bucket has one writer and two readers, all named roles in this account.',
    });
    for (const queue of [deadLetters, scheduleDeadLetters]) {
      Validations.of(queue).acknowledge({ id: 'AwsSolutions-SQS3', reason: 'These are the dead-letter queues.' });
    }
    const bedrockWildcards = 'Two named Bedrock models, with two wildcards each. The region: a cross-region '
      + 'inference profile forwards to whichever US region has room. The end of the model id: it matches every id '
      + 'that starts with the named model, so the version and throughput suffixes Bedrock appends are allowed, and '
      + 'no other model family is.';
    Validations.of(this).acknowledge(
      // Each wildcard is listed by name, so a new one fails the synth until it is explained here.
      {
        id: 'AwsSolutions-IAM5[Resource::<Exports25637AFB.Arn>/exports/v1/*]',
        reason: 'Objects under exports/v1/ in one bucket: the export files are named by month and cannot be listed ahead.',
      },
      ...foundationModelArns.map((arn) => ({ id: `AwsSolutions-IAM5[Resource::${arn}]`, reason: bedrockWildcards })),
      {
        id: 'AwsSolutions-IAM5[Resource::<DispatcherD4A12972.Arn>:*]',
        reason: 'The versions and aliases of one function, which grantInvoke adds for the scheduler.',
      },
      { id: 'AwsSolutions-L1', reason: 'Python 3.13 is the newest runtime the pinned wheels are built for.' },
    );
  }
}
