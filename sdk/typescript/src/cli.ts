// node src/cli.ts BASE_URL API_KEY PROMPT [MAX_TOKENS]
// Streams a completion and prints one JSON line: the pieces as they arrived and the final usage.
import { GatewayClient } from "./client.ts";

const [baseUrl, apiKey, prompt, maxTokens] = process.argv.slice(2);
if (!baseUrl || !apiKey || prompt === undefined) {
  console.error("usage: node src/cli.ts BASE_URL API_KEY PROMPT [MAX_TOKENS]");
  process.exit(2);
}
const client = new GatewayClient({ baseUrl, apiKey });
const pieces: string[] = [];
try {
  for await (const piece of client.stream({ prompt, maxTokens: Number(maxTokens ?? 16), temperature: 0 })) pieces.push(piece);
  console.log(JSON.stringify({ pieces, usage: client.lastStream?.usage, cached: client.lastStream?.cached }));
} catch (err) {
  console.error(String(err));
  process.exit(1);
}
