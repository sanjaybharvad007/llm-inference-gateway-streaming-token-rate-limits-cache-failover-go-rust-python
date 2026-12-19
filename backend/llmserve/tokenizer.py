"""The Rust tokenizer through ctypes, and a slow reference implementation in plain Python for testing it."""
import ctypes
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
EXT = "dylib" if sys.platform == "darwin" else "so"


class Tokenizer:
    """build/libbpetok, loaded with a merges file."""

    def __init__(self, merges_path):
        lib_path = pathlib.Path(os.environ.get("LLMGW_LIB_DIR", ROOT / "build")) / f"libbpetok.{EXT}"
        if not lib_path.exists():
            raise OSError(f"{lib_path} not found: run `make build` first")
        self._lib = ctypes.CDLL(str(lib_path))
        u32p = ctypes.POINTER(ctypes.c_uint32)
        self._lib.tok_load.restype = ctypes.c_void_p
        self._lib.tok_load.argtypes = [ctypes.c_char_p]
        self._lib.tok_free.argtypes = [ctypes.c_void_p]
        self._lib.tok_vocab_size.argtypes = [ctypes.c_void_p]
        self._lib.tok_count.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        self._lib.tok_encode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, u32p, ctypes.c_size_t]
        self._lib.tok_decode.argtypes = [ctypes.c_void_p, u32p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
        self._h = self._lib.tok_load(str(merges_path).encode())
        if not self._h:
            raise ValueError(f"{merges_path} is missing or not a merges file")
        self.vocab_size = self._lib.tok_vocab_size(self._h)

    def count(self, text) -> int:
        data = text if isinstance(text, bytes) else text.encode("utf-8")
        return self._lib.tok_count(self._h, data, len(data))

    def encode(self, text) -> list:
        data = text if isinstance(text, bytes) else text.encode("utf-8")
        out = (ctypes.c_uint32 * max(1, len(data)))()              # never more tokens than bytes
        n = self._lib.tok_encode(self._h, data, len(data), out, len(out))
        return list(out[:n])

    def decode_bytes(self, ids) -> bytes:
        arr = (ctypes.c_uint32 * max(1, len(ids)))(*ids)
        cap = 64 * len(ids) + 16
        while True:
            buf = ctypes.create_string_buffer(cap)
            n = self._lib.tok_decode(self._h, arr, len(ids), buf, cap)
            if n < 0:
                raise ValueError("token id out of range")
            if n <= cap:
                return buf.raw[:n]
            cap = n

    def decode(self, ids) -> str:
        return self.decode_bytes(ids).decode("utf-8", errors="replace")

    def __del__(self):
        if getattr(self, "_h", None):
            self._lib.tok_free(self._h)
            self._h = None


# ---- reference implementation: the algorithm written the obvious way, used only by tests ------------------

def reference_words(data: bytes) -> list:
    out, start, i = [], 0, 0
    space = b" \t\n\r\x0b\x0c"
    while i < len(data):
        while i < len(data) and data[i] in space:
            i += 1
        while i < len(data) and data[i] not in space:
            i += 1
        out.append(data[start:i])
        start = i
    return out


def reference_load(merges_path) -> list:
    lines = pathlib.Path(merges_path).read_text().split("\n")
    assert lines[0] == "bpetok 1"
    return [tuple(int(x) for x in line.split()) for line in lines[1:] if line]


def reference_encode(merges: list, data: bytes) -> list:
    rank = {pair: i for i, pair in enumerate(merges)}
    out = []
    for word in reference_words(data):
        tokens = list(word)
        while True:
            candidates = [(rank[p], p) for p in zip(tokens, tokens[1:]) if p in rank]
            if not candidates:
                break
            r, pair = min(candidates)
            merged, i = [], 0
            while i < len(tokens):
                if i + 1 < len(tokens) and (tokens[i], tokens[i + 1]) == pair:
                    merged.append(256 + r)
                    i += 2
                else:
                    merged.append(tokens[i])
                    i += 1
            tokens = merged
        out.extend(tokens)
    return out
