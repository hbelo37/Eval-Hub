export interface QualityHubOptions {
  apiUrl?: string;
  apiKey?: string;
  configPath?: string;
  agentVersion?: string;
  sampleRate?: number;
  batchSize?: number;
  flushIntervalMs?: number;
  maxQueue?: number;
  timeoutMs?: number;
  enabled?: boolean;
}

export interface LogRun {
  output: unknown;
  input?: unknown;
  goldKey?: string | null;
  latencyMs?: number | null;
  metadata?: Record<string, unknown>;
  agentVersion?: string;
}

export class QualityHub {
  constructor(opts?: QualityHubOptions);
  log(run: LogRun): void;
  trace<A extends unknown[], R>(
    fn: (...args: A) => R | Promise<R>,
    opts?: { goldKey?: (...args: A) => string | null; metadata?: Record<string, unknown> }
  ): (...args: A) => Promise<R>;
  flush(): Promise<void>;
  shutdown(): Promise<void>;
  evaluators(): Promise<Array<Record<string, unknown>>>;
}
export default QualityHub;
