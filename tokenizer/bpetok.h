/* bpetok: a byte-level BPE tokenizer written in Rust, behind a C interface.
 * The gateway (Go) uses it to count tokens for rate limits and billing; the model server (Python) uses it
 * to turn text into the ids the model was trained on. Both must count the same way, so both use this. */
#ifndef BPETOK_H
#define BPETOK_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

typedef struct tok tok;

/* Load a merges file written by `bpetok train`. NULL if the file is missing or malformed. */
tok *tok_load(const char *path);
void tok_free(tok *t);
int tok_vocab_size(const tok *t);
/* Number of tokens in the text. Any bytes are accepted. */
int tok_count(const tok *t, const char *text, size_t len);
/* Writes up to cap ids to out. Returns the number of tokens the text has (which may exceed cap). */
int tok_encode(const tok *t, const char *text, size_t len, uint32_t *out, size_t cap);
/* Writes up to cap bytes to out. Returns the number of bytes the ids decode to, or -1 if an id is out of range. */
int tok_decode(const tok *t, const uint32_t *ids, size_t n, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
#endif
