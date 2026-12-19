package main

import (
	"math"
	"sync"
	"time"
)

// Bucket is a token bucket: it holds up to capacity tokens and refills continuously at capacity per minute.
// A request takes what it needs or is refused with the time until enough will be there.
type Bucket struct {
	capacity float64
	tokens   float64
	last     time.Time
}

func newBucket(perMinute float64, now time.Time) *Bucket {
	return &Bucket{capacity: perMinute, tokens: perMinute, last: now}
}

func (b *Bucket) refill(now time.Time) {
	if elapsed := now.Sub(b.last).Seconds(); elapsed > 0 {
		b.tokens = math.Min(b.capacity, b.tokens+elapsed*b.capacity/60)
		b.last = now
	}
}

// take removes n tokens if they are there. Otherwise it removes nothing and returns how long to wait.
// A request for more than the capacity can never succeed; it is told to wait a full minute.
func (b *Bucket) take(n float64, now time.Time) (bool, time.Duration) {
	b.refill(now)
	if n <= b.tokens {
		b.tokens -= n
		return true, 0
	}
	if n > b.capacity {
		return false, time.Minute
	}
	return false, time.Duration((n - b.tokens) / (b.capacity / 60) * float64(time.Second))
}

func (b *Bucket) give(n float64, now time.Time) {
	b.refill(now)
	b.tokens = math.Min(b.capacity, b.tokens+n)
}

// Limits are one API key's allowances per minute. Zero means unlimited.
type Limits struct {
	RPM float64 `json:"rpm"`
	TPM float64 `json:"tpm"`
}

// Limiter keeps a request bucket and a token bucket per API key.
type Limiter struct {
	mu       sync.Mutex
	limits   map[string]Limits
	requests map[string]*Bucket
	tokens   map[string]*Bucket
	now      func() time.Time
}

func NewLimiter(limits map[string]Limits, now func() time.Time) *Limiter {
	l := &Limiter{limits: limits, requests: map[string]*Bucket{}, tokens: map[string]*Bucket{}, now: now}
	for key, lim := range limits {
		if lim.RPM > 0 {
			l.requests[key] = newBucket(lim.RPM, now())
		}
		if lim.TPM > 0 {
			l.tokens[key] = newBucket(lim.TPM, now())
		}
	}
	return l
}

// Known reports whether the key exists.
func (l *Limiter) Known(key string) bool {
	_, ok := l.limits[key]
	return ok
}

// TakeRequest charges one request to the key.
func (l *Limiter) TakeRequest(key string) (bool, time.Duration) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if b := l.requests[key]; b != nil {
		return b.take(1, l.now())
	}
	return true, 0
}

// TakeTokens reserves n model tokens for the key: the prompt plus the most the completion may use.
func (l *Limiter) TakeTokens(key string, n int) (bool, time.Duration) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if b := l.tokens[key]; b != nil {
		return b.take(float64(n), l.now())
	}
	return true, 0
}

// RefundTokens gives back the part of a reservation that was not used.
func (l *Limiter) RefundTokens(key string, n int) {
	if n <= 0 {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if b := l.tokens[key]; b != nil {
		b.give(float64(n), l.now())
	}
}
