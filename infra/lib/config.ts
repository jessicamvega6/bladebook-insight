/** Per-environment settings. Nothing secret lives here. */
export interface EnvConfig {
  readonly account: string;
  readonly region: string;
  /** Destroyed with the stack in dev; kept in prod. */
  readonly retainData: boolean;
  readonly models: {
    /** Bedrock inference profile ids. The agent, the duplicate checker, and the eval judge. */
    readonly analyst: string;
    readonly checker: string;
    readonly judge: string;
  };
  /** Runs the monthly check at this hour on the 1st, after BladeBook's 4 AM export. */
  readonly scheduleHour: number;
  readonly scheduleTimezone: string;
  /** How many coaches' agents may run at once: a ceiling on spend per minute. */
  readonly maxConcurrentRuns: number;
}

export const ENVIRONMENTS: Record<string, EnvConfig> = {
  dev: {
    account: '793581837527',
    region: 'us-east-1',
    retainData: false,
    models: {
      analyst: 'us.anthropic.claude-opus-5-6',
      checker: 'us.anthropic.claude-haiku-5-5',
      judge: 'us.amazon.nova-pro-v1:0',
    },
    scheduleHour: 7,
    scheduleTimezone: 'America/Chicago',
    maxConcurrentRuns: 2,
  },
};

export const prefix = (env: string) => `bladebook-insights-${env}`;
/** Fixed names are the contract with BladeBook's stack, which grants itself access by name. */
export const exportBucketName = (env: string, account: string) => `${prefix(env)}-exports-${account}`;
export const apiFunctionName = (env: string) => `${prefix(env)}-api`;
