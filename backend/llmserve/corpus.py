"""Synthetic training text: short operational log sentences built from templates.

The model only has to be a real autoregressive language model with a real tokenizer, so that the gateway in
front of it handles real token streams. What it says is beside the point.
"""
import random

SUBJECTS = ["the service", "the worker", "the gateway", "the database", "the cache", "the scheduler", "the queue", "the replica", "the client", "the balancer"]
VERBS = ["returned", "reported", "logged", "raised", "handled", "retried", "dropped", "accepted", "rejected", "forwarded"]
OBJECTS = ["a timeout", "an error", "a request", "a response", "a warning", "a connection", "a batch", "a token", "a retry", "a heartbeat"]
TAILS = ["after {n} seconds", "in {n} milliseconds", "on attempt {n}", "for tenant {n}", "at offset {n}", "with status {n}", "from shard {n}", "under load", "without errors", "as expected"]


def sentence(rng: random.Random) -> str:
    tail = rng.choice(TAILS).format(n=rng.choice([1, 2, 3, 5, 10, 30, 200, 404, 500, 503]))
    return f"{rng.choice(SUBJECTS)} {rng.choice(VERBS)} {rng.choice(OBJECTS)} {tail} ."


def generate(sentences: int = 8000, seed: int = 0) -> str:
    rng = random.Random(seed)
    return "\n".join(sentence(rng) for _ in range(sentences)) + "\n"


def prompts(n: int, seed: int = 0) -> list:
    """Prompts a user of this model might send: the start of a sentence."""
    rng = random.Random(seed)
    return [f"{rng.choice(SUBJECTS)} {rng.choice(VERBS)}" for _ in range(n)]
