"""A small decoder-only transformer over BPE tokens: enough to produce real token streams."""
import json
import math
import pathlib

import torch
import torch.nn as nn
import torch.nn.functional as F


class Block(nn.Module):
    def __init__(self, dim: int, heads: int):
        super().__init__()
        self.ln1, self.ln2 = nn.LayerNorm(dim), nn.LayerNorm(dim)
        self.attn = nn.MultiheadAttention(dim, heads, batch_first=True)
        self.mlp = nn.Sequential(nn.Linear(dim, 4 * dim), nn.GELU(), nn.Linear(4 * dim, dim))

    def forward(self, x, mask):
        h = self.ln1(x)
        x = x + self.attn(h, h, h, attn_mask=mask, need_weights=False)[0]
        return x + self.mlp(self.ln2(x))


class TinyGPT(nn.Module):
    def __init__(self, vocab: int, dim: int = 96, heads: int = 4, layers: int = 2, context: int = 48):
        super().__init__()
        self.config = {"vocab": vocab, "dim": dim, "heads": heads, "layers": layers, "context": context}
        self.context = context
        self.tok, self.pos = nn.Embedding(vocab, dim), nn.Embedding(context, dim)
        self.blocks = nn.ModuleList(Block(dim, heads) for _ in range(layers))
        self.ln, self.head = nn.LayerNorm(dim), nn.Linear(dim, vocab, bias=False)

    def forward(self, ids):
        t = ids.shape[1]
        x = self.tok(ids) + self.pos(torch.arange(t, device=ids.device))
        mask = torch.triu(torch.ones(t, t, dtype=torch.bool, device=ids.device), diagonal=1)
        for block in self.blocks:
            x = block(x, mask)
        return self.head(self.ln(x))

    @torch.no_grad()
    def generate(self, ids: list, max_new: int, temperature: float = 0.0, seed: int = 0):
        """Yield one new token id at a time. Temperature 0 is greedy and therefore repeatable."""
        self.eval()
        gen = torch.Generator().manual_seed(seed)
        ids = list(ids) or [10]                                     # an empty prompt starts from a newline
        for _ in range(max_new):
            window = torch.tensor([ids[-self.context:]], dtype=torch.long)
            logits = self(window)[0, -1]
            if temperature <= 0:
                nxt = int(torch.argmax(logits))
            else:
                nxt = int(torch.multinomial(F.softmax(logits / temperature, dim=-1), 1, generator=gen))
            ids.append(nxt)
            yield nxt

    def save(self, directory):
        d = pathlib.Path(directory)
        d.mkdir(parents=True, exist_ok=True)
        torch.save(self.state_dict(), d / "model.pt")
        (d / "model.json").write_text(json.dumps(self.config))

    @classmethod
    def load(cls, directory):
        d = pathlib.Path(directory)
        model = cls(**json.loads((d / "model.json").read_text()))
        model.load_state_dict(torch.load(d / "model.pt", map_location="cpu"))
        return model.eval()


def train(model: TinyGPT, ids: list, steps: int = 400, batch: int = 32, lr: float = 3e-3, seed: int = 0, log=None) -> float:
    torch.manual_seed(seed)
    data = torch.tensor(ids, dtype=torch.long)
    opt = torch.optim.AdamW(model.parameters(), lr=lr)
    model.train()
    loss = torch.tensor(float("nan"))
    for step in range(steps):
        starts = torch.randint(0, len(data) - model.context - 1, (batch,))
        x = torch.stack([data[s:s + model.context] for s in starts])
        y = torch.stack([data[s + 1:s + model.context + 1] for s in starts])
        loss = F.cross_entropy(model(x).reshape(-1, model.config["vocab"]), y.reshape(-1))
        opt.zero_grad()
        loss.backward()
        opt.step()
        if log and (step + 1) % 100 == 0:
            log(f"step {step + 1}: loss {float(loss.detach()):.3f} (uniform would be {math.log(model.config['vocab']):.3f})")
    model.eval()
    return float(loss.detach())
