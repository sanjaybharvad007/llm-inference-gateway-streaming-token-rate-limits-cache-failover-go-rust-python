# Design

## Tokenizer (Rust)

Byte-level byte-pair encoding. The 256 byte values are the first 256 tokens; every merge adds one token
made of two existing ones.

### Words

Text is split into words before merging, and a word carries its leading whitespace: `"the service"` is the
two words `"the"` and `" service"`. Merges never cross a word boundary. This keeps training fast (pairs are
counted per distinct word and weighted by how often the word occurs) and makes encoding independent per
word, which is what makes the cross-check against a simple reference implementation practical.

### Training

Repeatedly: count adjacent pairs over all words, take the most frequent, replace it everywhere with a new
token. Ties are broken by the smaller pair of ids, so training the same text twice writes the same file
byte for byte; a test checks that.

### File format

A text file: the line `bpetok 1`, then one merge per line as two token ids. A merge may only refer to
tokens that exist at that point; a file that refers forward is rejected at load.

### C interface

`tok_load`, `tok_free`, `tok_vocab_size`, `tok_count`, `tok_encode`, `tok_decode`. All take a pointer and a
length; none keeps a pointer after returning. A loaded tokenizer is immutable, so the gateway calls
`tok_count` from many goroutines without a lock.

## Gateway (Go)
