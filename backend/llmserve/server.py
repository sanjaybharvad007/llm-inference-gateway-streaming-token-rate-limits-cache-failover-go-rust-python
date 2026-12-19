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
