"""The model server: POST /generate streams tokens as server-sent events.

    python -m llmserve.server --model artifacts/model --port 9001 --name replica-a

Request:   {"prompt": "the service", "max_tokens": 16, "temperature": 0, "seed": 0}
Response:  text/event-stream
           data: {"text": " returned"}            one event per generated token
           ...
           data: {"done": true, "prompt_tokens": 2, "completion_tokens": 16, "finish_reason": "length"}

Generation stops at max_tokens ("length") or at the end of a sentence ("stop").

Two switches exist for experiments and are off by default:
  --token-delay-ms   wait this long before each token, to stand in for a model that is not tiny
  --fail-rate        answer this fraction of requests with HTTP 500 before producing anything
"""
import argparse
import json
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import model as model_mod
from . import tokenizer as tokenizer_mod


def make_handler(net, tok, name: str, token_delay: float, fail_rate: float, lock: threading.Lock):
    rng = random.Random(0)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _json(self, status: int, body: dict):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                self._json(200, {"status": "ok", "name": name, "vocab": tok.vocab_size})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/generate":
                return self._json(404, {"error": "not found"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                prompt, max_tokens = str(body["prompt"]), int(body.get("max_tokens", 16))
                temperature, seed = float(body.get("temperature", 0.0)), int(body.get("seed", 0))
                if not 1 <= max_tokens <= 1024:
                    raise ValueError("max_tokens out of range")
            except (KeyError, ValueError, TypeError) as exc:
                return self._json(400, {"error": f"bad request: {exc}"})
            if fail_rate > 0 and rng.random() < fail_rate:
                return self._json(500, {"error": "injected failure"})
            ids = tok.encode(prompt)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Backend", name)
            self.end_headers()
            self.close_connection = True

            def event(payload: dict):
                self.wfile.write(b"data: " + json.dumps(payload).encode() + b"\n\n")
                self.wfile.flush()

            produced, finish, pending = 0, "length", b""
            try:
                with lock:                                   # one generation at a time per replica, as on one accelerator
                    for token in net.generate(ids, max_tokens, temperature, seed):
                        if token_delay:
                            time.sleep(token_delay)
                        produced += 1
                        pending += tok.decode_bytes([token])
                        try:
                            piece = pending.decode("utf-8")  # a token can end in the middle of a multi-byte character
                        except UnicodeDecodeError:
                            continue
                        pending = b""
                        event({"text": piece})
                        if "\n" in piece:
                            finish = "stop"
                            break
                if pending:
                    event({"text": pending.decode("utf-8", errors="replace")})
                event({"done": True, "prompt_tokens": len(ids), "completion_tokens": produced, "finish_reason": finish})
            except (BrokenPipeError, ConnectionResetError):
                pass                                         # the client went away; nothing to tell it

    return Handler


def serve(model_dir, port: int, name: str = "replica", token_delay_ms: float = 0.0, fail_rate: float = 0.0) -> ThreadingHTTPServer:
    import pathlib
    import torch
    torch.set_num_threads(1)
    tok = tokenizer_mod.Tokenizer(pathlib.Path(model_dir) / "merges.txt")
    net = model_mod.TinyGPT.load(model_dir)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(net, tok, name, token_delay_ms / 1000.0, fail_rate, threading.Lock()))
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Streaming model server")
    ap.add_argument("--model", required=True)
    ap.add_argument("--port", type=int, default=9001)
    ap.add_argument("--name", default="replica")
    ap.add_argument("--token-delay-ms", type=float, default=0.0)
    ap.add_argument("--fail-rate", type=float, default=0.0)
    args = ap.parse_args()
    httpd = serve(args.model, args.port, args.name, args.token_delay_ms, args.fail_rate)
    print(f"{args.name} listening on 127.0.0.1:{args.port}", flush=True)
    httpd.serve_forever()
