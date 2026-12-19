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
