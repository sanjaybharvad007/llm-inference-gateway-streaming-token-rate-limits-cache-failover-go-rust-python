package main

import (
	"container/list"
	"strings"
	"sync"
	"time"
	"unicode"
)

// Completion is a finished response: what is cached and what is replayed on a hit.
type Completion struct {
	Pieces           []string
	PromptTokens     int
	CompletionTokens int
	FinishReason     string
	Backend          string
}

func (c *Completion) Text() string { return strings.Join(c.Pieces, "") }

type entry struct {
	key     string
	value   *Completion
	expires time.Time
}

// Cache is a least-recently-used cache with a time to live. Only deterministic requests (temperature 0)
// are ever stored: for those, the same prompt always produces the same completion.
type Cache struct {
	mu       sync.Mutex
	capacity int
	ttl      time.Duration
	order    *list.List // front = most recently used
	items    map[string]*list.Element
	now      func() time.Time
	Hits     int64
	Misses   int64
}

func NewCache(capacity int, ttl time.Duration, now func() time.Time) *Cache {
	return &Cache{capacity: capacity, ttl: ttl, order: list.New(), items: map[string]*list.Element{}, now: now}
}

func (c *Cache) Get(key string) *Completion {
	if c == nil || c.capacity <= 0 {
		return nil
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	el, ok := c.items[key]
	if ok && c.now().After(el.Value.(*entry).expires) {
		c.order.Remove(el)
		delete(c.items, key)
		ok = false
	}
	if !ok {
		c.Misses++
		return nil
	}
	c.order.MoveToFront(el)
	c.Hits++
	return el.Value.(*entry).value
}

func (c *Cache) Put(key string, value *Completion) {
	if c == nil || c.capacity <= 0 {
		return
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if el, ok := c.items[key]; ok {
		el.Value = &entry{key, value, c.now().Add(c.ttl)}
		c.order.MoveToFront(el)
		return
	}
	c.items[key] = c.order.PushFront(&entry{key, value, c.now().Add(c.ttl)})
	for c.order.Len() > c.capacity {
		oldest := c.order.Back()
		c.order.Remove(oldest)
		delete(c.items, oldest.Value.(*entry).key)
	}
}

func (c *Cache) Len() int {
	if c == nil {
		return 0
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.order.Len()
}

// Normalise maps prompts that differ only in letter case and spacing to one cache key. It raises the hit
// rate and can return an answer that was generated for a slightly different prompt; the experiments
// measure how often that answer is not the one the model would have given.
func Normalise(prompt string) string {
	var b strings.Builder
	space := false
	for _, r := range strings.TrimSpace(prompt) {
		if unicode.IsSpace(r) {
			space = true
			continue
		}
		if space {
			b.WriteByte(' ')
			space = false
		}
		b.WriteRune(unicode.ToLower(r))
	}
	return b.String()
}
