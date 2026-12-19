// Client for the gateway's /v1/completions endpoint, with streaming.
//
//   const client = new GatewayClient({ baseUrl: "http://127.0.0.1:8080", apiKey: "team-a" });
//   for await (const piece of client.stream({ prompt: "the service", maxTokens: 16 })) process.stdout.write(piece);
//   const { text, usage, cached } = await client.complete({ prompt: "the service" });

export interface CompletionRequest {
  prompt: string;
  maxTokens?: number;
  temperature?: number;
  seed?: number;
}

export interface Usage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface Completion {
  id: string;
  text: string;
  usage: Usage;
  cached: boolean;
  backend: string;
  finish_reason: string;
}

export interface ClientOptions {
  baseUrl: string;
  apiKey: string;
  /** How many times to wait and try again after a 429. Default 0: the caller decides. */
  maxRateLimitRetries?: number;
  /** Never wait longer than this for one retry, whatever the server says. Default 60 s. */
  maxRetryWaitMs?: number;
  fetch?: typeof fetch;
  sleep?: (ms: number) => Promise<void>;
}

export class GatewayError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "GatewayError";
    this.status = status;
  }
}

export class RateLimitError extends GatewayError {
  /** Which allowance ran out: "requests" or "tokens". */
  limit: string;
  retryAfterSeconds: number;
  constructor(message: string, limit: string, retryAfterSeconds: number) {
    super(429, message);
    this.name = "RateLimitError";
    this.limit = limit;
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

/** A stream that ended with an error after some text had already arrived. */
export class StreamInterruptedError extends GatewayError {
  /** The text received before the failure. */
  partial: string;
  constructor(message: string, partial: string) {
    super(502, message);
    this.name = "StreamInterruptedError";
    this.partial = partial;
  }
}

/**
 * Incremental parser for server-sent events. Network chunks do not respect event boundaries, so feed()
 * keeps whatever is incomplete and returns only the payloads of finished events.
 */
export class SseParser {
  private buffer = "";

  feed(chunk: string): string[] {
    this.buffer += chunk;
    const out: string[] = [];
    for (;;) {
      const end = this.buffer.indexOf("\n\n");
      if (end < 0) break;
      const block = this.buffer.slice(0, end);
      this.buffer = this.buffer.slice(end + 2);
      const data = block.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).replace(/^ /, ""));
      if (data.length > 0) out.push(data.join("\n"));
    }
    return out;
  }

  /** Text that has arrived but does not yet form a whole event. */
  get pending(): string {
    return this.buffer;
  }
}

export class GatewayClient {
  private readonly options: ClientOptions;
  /** Filled in when a stream finishes: usage and whether the answer came from the cache. */
  lastStream: Omit<Completion, "text"> | null = null;

  constructor(options: ClientOptions) {
    this.options = { ...options, baseUrl: options.baseUrl.replace(/\/+$/, "") };
  }

  private async post(request: CompletionRequest, stream: boolean): Promise<Response> {
    const doFetch = this.options.fetch ?? fetch;
    const sleep = this.options.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
    const body = JSON.stringify({ prompt: request.prompt, max_tokens: request.maxTokens, temperature: request.temperature, seed: request.seed, stream });
    for (let attempt = 0; ; attempt++) {
      const response = await doFetch(`${this.options.baseUrl}/v1/completions`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${this.options.apiKey}` },
        body,
      });
      if (response.ok) return response;
      let detail: any = {};
      try {
        detail = await response.json();
      } catch {
        // a non-JSON error body: report the status alone
      }
      const message = detail.error ?? `HTTP ${response.status}`;
      if (response.status !== 429) throw new GatewayError(response.status, message);
      const wait = Number(detail.retry_after_seconds ?? response.headers.get("Retry-After") ?? 1);
      if (attempt >= (this.options.maxRateLimitRetries ?? 0) || wait * 1000 > (this.options.maxRetryWaitMs ?? 60_000)) {
        throw new RateLimitError(message, detail.limit ?? "requests", wait);
      }
      await sleep(Math.ceil(wait * 1000));
    }
  }

  async complete(request: CompletionRequest): Promise<Completion> {
    return (await (await this.post(request, false)).json()) as Completion;
  }

  /** Yields the completion piece by piece as the model produces it. */
  async *stream(request: CompletionRequest): AsyncGenerator<string, void, void> {
    this.lastStream = null;
    const response = await this.post(request, true);
    const parser = new SseParser();
    const decoder = new TextDecoder();
    let text = "";
    for await (const chunk of response.body as unknown as AsyncIterable<Uint8Array>) {
      for (const data of parser.feed(decoder.decode(chunk, { stream: true }))) {
        if (data === "[DONE]") return;
        const event = JSON.parse(data);
        if (event.error) throw new StreamInterruptedError(event.error, text);
        if (event.done) {
          const { done: _done, ...rest } = event;
          this.lastStream = rest;
        } else if (typeof event.text === "string") {
          text += event.text;
          yield event.text;
        }
      }
    }
    if (this.lastStream === null) throw new StreamInterruptedError("the connection closed before the stream finished", text);
  }
}
