package main

import (
	"sync"
	"sync/atomic"
	"time"
)

// Breaker is a circuit breaker for one backend.
//
//	closed     requests flow; consecutive failures are counted
//	open       after `threshold` failures in a row: no requests for `cooldown`
//	half-open  after the cooldown one trial request is let through; success closes, failure reopens
type Breaker struct {
	mu        sync.Mutex
	threshold int
	cooldown  time.Duration
	failures  int
	openedAt  time.Time
	open      bool
	trial     bool // a half-open trial is in flight
	now       func() time.Time
}

func NewBreaker(threshold int, cooldown time.Duration, now func() time.Time) *Breaker {
	return &Breaker{threshold: threshold, cooldown: cooldown, now: now}
}

// Allow reports whether a request may be sent now. If it returns true the caller must report the outcome.
func (b *Breaker) Allow() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.open {
		return true
	}
	if b.now().Sub(b.openedAt) >= b.cooldown && !b.trial {
		b.trial = true
		return true
	}
	return false
}

func (b *Breaker) Success() {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.failures, b.open, b.trial = 0, false, false
}

func (b *Breaker) Failure() {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.failures++
	if b.trial || b.failures >= b.threshold {
		b.open, b.trial, b.openedAt = true, false, b.now()
	}
}

// State is "closed", "open" or "half-open".
func (b *Breaker) State() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	switch {
	case !b.open:
		return "closed"
	case b.trial || b.now().Sub(b.openedAt) >= b.cooldown:
		return "half-open"
	default:
		return "open"
	}
}

// Backend is one model server replica.
type Backend struct {
	Name     string
	URL      string
	inflight atomic.Int64
	breaker  *Breaker
	ok       atomic.Int64
	failed   atomic.Int64
}

// Balancer chooses a backend for each attempt.
type Balancer struct {
	backends []*Backend
	policy   string // "least_inflight" or "round_robin"
	next     atomic.Uint64
}

func NewBalancer(backends []*Backend, policy string) *Balancer {
	return &Balancer{backends: backends, policy: policy}
}

// Pick returns a backend whose breaker allows a request and that is not in `tried`, or nil.
// least_inflight prefers the replica with the fewest requests in progress, which steers load away from a
// slow replica without knowing why it is slow; ties rotate.
func (b *Balancer) Pick(tried map[string]bool) *Backend {
	n := len(b.backends)
	start := int(b.next.Add(1) % uint64(n))
	var best *Backend
	for i := 0; i < n; i++ {
		candidate := b.backends[(start+i)%n]
		if tried[candidate.Name] {
			continue
		}
		if b.policy == "round_robin" {
			if candidate.breaker.Allow() {
				return candidate
			}
			continue
		}
		if best == nil || candidate.inflight.Load() < best.inflight.Load() {
			if candidate.breaker.State() != "open" {
				best = candidate
			}
		}
	}
	if best != nil && !best.breaker.Allow() {
		tried[best.Name] = true // half-open with a trial already in flight: look elsewhere
		return b.Pick(tried)
	}
	return best
}
