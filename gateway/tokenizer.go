package main

// The Rust tokenizer, through cgo. Build it first (`make tokenizer`).

/*
#cgo CFLAGS: -I${SRCDIR}/../tokenizer
#cgo LDFLAGS: -L${SRCDIR}/../build -lbpetok -Wl,-rpath,${SRCDIR}/../build
#include <stdlib.h>
#include "bpetok.h"
*/
import "C"

import (
	"errors"
	"unsafe"
)

// Tokenizer counts tokens exactly as the model server does, because it is the same code.
type Tokenizer struct{ h *C.tok }

func LoadTokenizer(path string) (*Tokenizer, error) {
	cpath := C.CString(path)
	defer C.free(unsafe.Pointer(cpath))
	h := C.tok_load(cpath)
	if h == nil {
		return nil, errors.New("missing or invalid merges file: " + path)
	}
	return &Tokenizer{h}, nil
}

// Count is safe for concurrent use.
func (t *Tokenizer) Count(text string) int {
	if len(text) == 0 {
		return 0
	}
	ctext := C.CString(text)
	defer C.free(unsafe.Pointer(ctext))
	return int(C.tok_count(t.h, ctext, C.size_t(len(text))))
}

func (t *Tokenizer) VocabSize() int { return int(C.tok_vocab_size(t.h)) }
func (t *Tokenizer) Close()         { C.tok_free(t.h) }
