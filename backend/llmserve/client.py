"""A small client for the gateway and for a model server directly, with timings. Standard library only."""
import http.client
import json
import time
import urllib.parse


class Result:
    __slots__ = ("status", "pieces", "final", "error", "ttft_ms", "total_ms", "headers")

    def __init__(self):
        self.status, self.pieces, self.final, self.error = 0, [], {}, None
        self.ttft_ms, self.total_ms, self.headers = None, 0.0, {}

    @property
    def text(self) -> str:
        return "".join(self.pieces)

    @property
    def ok(self) -> bool:
        return self.status == 200 and self.error is None


def _post(url: str, path: str, body: dict, key: str = None, timeout: float = 30.0) -> Result:
    """POST and read a JSON or event-stream response. Never raises for HTTP or connection failures."""
    u = urllib.parse.urlparse(url)
    out, began = Result(), time.perf_counter()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
    try:
        conn.request("POST", path, json.dumps(body), headers)
        resp = conn.getresponse()
        out.status, out.headers = resp.status, dict(resp.getheaders())
        if resp.getheader("Content-Type", "").startswith("text/event-stream"):
            done = False
            for raw in resp:
                line = raw.decode().rstrip("\n")
                if not line.startswith("data: "):
                    continue
                if line == "data: [DONE]":
                    done = True
                    break
                event = json.loads(line[6:])
                if "error" in event:
                    out.error = event["error"]
                elif event.get("done"):
                    out.final, done = event, True
                else:
                    if out.ttft_ms is None:
                        out.ttft_ms = (time.perf_counter() - began) * 1000
                    out.pieces.append(event["text"])
            if not done and out.error is None:
                out.error = "stream ended early"
        else:
            data = json.loads(resp.read() or b"{}")
            if resp.status == 200:
                out.final, out.pieces = data, [data.get("text", "")]
            else:
                out.error, out.final = data.get("error", f"HTTP {resp.status}"), data
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
        out.error = f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()
    out.total_ms = (time.perf_counter() - began) * 1000
    return out


def complete(gateway_url: str, key: str, prompt: str, max_tokens: int = 16, temperature: float = 0.0, stream: bool = False, seed: int = 0) -> Result:
    return _post(gateway_url, "/v1/completions", {"prompt": prompt, "max_tokens": max_tokens, "temperature": temperature, "stream": stream, "seed": seed}, key)


def generate(replica_url: str, prompt: str, max_tokens: int = 16, temperature: float = 0.0, seed: int = 0) -> Result:
    """Call a model server directly, without the gateway."""
    return _post(replica_url, "/generate", {"prompt": prompt, "max_tokens": max_tokens, "temperature": temperature, "seed": seed})
