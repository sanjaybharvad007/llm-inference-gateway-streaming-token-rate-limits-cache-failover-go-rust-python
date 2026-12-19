import { test } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { GatewayClient, GatewayError, RateLimitError, SseParser, StreamInterruptedError } from "../src/client.ts";

type Handler = (req: http.IncomingMessage, body: any, res: http.ServerResponse) => void;

async function withServer(handler: Handler, run: (baseUrl: string) => Promise<void>) {
  const server = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => handler(req, raw ? JSON.parse(raw) : {}, res));
  });
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
  try {
    await run(`http://127.0.0.1:${(server.address() as AddressInfo).port}`);
  } finally {
    server.closeAllConnections();
    await new Promise((r) => server.close(r));
  }
}

const usage = { prompt_tokens: 3, completion_tokens: 2, total_tokens: 5 };

test("the parser handles events split at every possible position", () => {
  const wire = 'data: {"text":" a"}\n\ndata: {"text":" b"}\n\ndata: [DONE]\n\n';
  for (let cut = 0; cut <= wire.length; cut++) {
    const parser = new SseParser();
    const got = [...parser.feed(wire.slice(0, cut)), ...parser.feed(wire.slice(cut))];
    assert.deepEqual(got, ['{"text":" a"}', '{"text":" b"}', "[DONE]"], `cut at ${cut}`);
    assert.equal(parser.pending, "");
  }
});

test("the parser ignores comments and keeps an unfinished event", () => {
  const parser = new SseParser();
  assert.deepEqual(parser.feed(": keep-alive\n\ndata: one\n\ndata: tw"), ["one"]);
  assert.equal(parser.pending, "data: tw");
  assert.deepEqual(parser.feed("o\n\n"), ["two"]);
});

test("complete sends the key and the request and returns the completion", async () => {
  await withServer(
    (req, body, res) => {
      assert.equal(req.headers.authorization, "Bearer team-a");
      assert.deepEqual(body, { prompt: "hi", max_tokens: 7, temperature: 0, stream: false });
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ id: "cmpl-1", text: " there", usage, cached: false, backend: "b0", finish_reason: "stop" }));
    },
    async (baseUrl) => {
      const client = new GatewayClient({ baseUrl: baseUrl + "/", apiKey: "team-a" });
      const out = await client.complete({ prompt: "hi", maxTokens: 7, temperature: 0 });
      assert.equal(out.text, " there");
      assert.deepEqual(out.usage, usage);
    },
  );
});

test("stream yields pieces in order and records the final event", async () => {
  await withServer(
    (_req, body, res) => {
      assert.equal(body.stream, true);
      res.setHeader("Content-Type", "text/event-stream");
      res.write('data: {"text":" a"}\n\ndata: {"te');
      setTimeout(() => {
        res.write('xt":" b"}\n\n');
        res.end(`data: ${JSON.stringify({ done: true, id: "cmpl-2", cached: true, backend: "b1", finish_reason: "stop", usage })}\n\ndata: [DONE]\n\n`);
      }, 10);
    },
    async (baseUrl) => {
      const client = new GatewayClient({ baseUrl, apiKey: "k" });
      const pieces: string[] = [];
      for await (const piece of client.stream({ prompt: "hi" })) pieces.push(piece);
      assert.deepEqual(pieces, [" a", " b"]);
      assert.equal(client.lastStream?.cached, true);
      assert.deepEqual(client.lastStream?.usage, usage);
    },
  );
});

test("an error inside a stream carries the text received so far", async () => {
  await withServer(
    (_req, _body, res) => {
      res.setHeader("Content-Type", "text/event-stream");
      res.end('data: {"text":" partial"}\n\ndata: {"error":"b0: connection reset"}\n\ndata: [DONE]\n\n');
    },
    async (baseUrl) => {
      const client = new GatewayClient({ baseUrl, apiKey: "k" });
      const pieces: string[] = [];
      await assert.rejects(
        (async () => {
          for await (const piece of client.stream({ prompt: "hi" })) pieces.push(piece);
        })(),
        (err: unknown) => err instanceof StreamInterruptedError && err.partial === " partial" && /connection reset/.test(err.message),
      );
      assert.deepEqual(pieces, [" partial"]);
    },
  );
});

test("a stream that closes without a final event is an error, not a short answer", async () => {
  await withServer(
    (_req, _body, res) => {
      res.setHeader("Content-Type", "text/event-stream");
      res.end('data: {"text":" cut"}\n\n');
    },
    async (baseUrl) => {
      const client = new GatewayClient({ baseUrl, apiKey: "k" });
      await assert.rejects(
        (async () => {
          for await (const _ of client.stream({ prompt: "hi" })) void _;
        })(),
        StreamInterruptedError,
      );
    },
  );
});

test("a 429 becomes a RateLimitError with the limit and the wait", async () => {
  await withServer(
    (_req, _body, res) => {
      res.statusCode = 429;
      res.setHeader("Retry-After", "8");
      res.end(JSON.stringify({ error: "rate limit exceeded: tokens per minute", limit: "tokens", retry_after_seconds: 7.5 }));
    },
    async (baseUrl) => {
      const client = new GatewayClient({ baseUrl, apiKey: "k" });
      await assert.rejects(client.complete({ prompt: "hi" }), (err: unknown) => err instanceof RateLimitError && err.limit === "tokens" && err.retryAfterSeconds === 7.5 && err.status === 429);
    },
  );
});

test("with retries enabled the client waits as told and tries again", async () => {
  let calls = 0;
  const slept: number[] = [];
  await withServer(
    (_req, _body, res) => {
      calls++;
      if (calls <= 2) {
        res.statusCode = 429;
        res.end(JSON.stringify({ error: "slow down", limit: "requests", retry_after_seconds: 0.25 }));
      } else {
        res.end(JSON.stringify({ id: "x", text: " ok", usage, cached: false, backend: "b0", finish_reason: "stop" }));
      }
    },
    async (baseUrl) => {
      const client = new GatewayClient({ baseUrl, apiKey: "k", maxRateLimitRetries: 2, sleep: async (ms) => void slept.push(ms) });
      assert.equal((await client.complete({ prompt: "hi" })).text, " ok");
      assert.deepEqual(slept, [250, 250]);
      assert.equal(calls, 3);
    },
  );
});

test("the client gives up when the wait is longer than it is willing to sleep", async () => {
  const slept: number[] = [];
  await withServer(
    (_req, _body, res) => {
      res.statusCode = 429;
      res.end(JSON.stringify({ error: "slow down", limit: "tokens", retry_after_seconds: 60 }));
    },
    async (baseUrl) => {
      const client = new GatewayClient({ baseUrl, apiKey: "k", maxRateLimitRetries: 5, maxRetryWaitMs: 1000, sleep: async (ms) => void slept.push(ms) });
      await assert.rejects(client.complete({ prompt: "hi" }), RateLimitError);
      assert.deepEqual(slept, []);
    },
  );
});

test("other failures are GatewayErrors with the status, JSON body or not", async () => {
  let n = 0;
  await withServer(
    (_req, _body, res) => {
      n++;
      res.statusCode = n === 1 ? 401 : 502;
      res.end(n === 1 ? JSON.stringify({ error: "missing or unknown API key" }) : "<html>bad gateway</html>");
    },
    async (baseUrl) => {
      const client = new GatewayClient({ baseUrl, apiKey: "k", maxRateLimitRetries: 3 });
      await assert.rejects(client.complete({ prompt: "hi" }), (e: unknown) => e instanceof GatewayError && !(e instanceof RateLimitError) && e.status === 401 && /unknown API key/.test(e.message));
      await assert.rejects(client.complete({ prompt: "hi" }), (e: unknown) => e instanceof GatewayError && e.status === 502 && e.message === "HTTP 502");
      assert.equal(n, 2, "errors other than 429 are not retried");
    },
  );
});
