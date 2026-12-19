package main

import (
	"testing"
	"time"
)

func TestBreakerOpensAfterConsecutiveFailures(t *testing.T) {
	c := newClock()
	b := NewBreaker(3, time.Second, c.now)
	b.Failure()
	b.Failure()
	b.Success() // resets the run
	b.Failure()
	b.Failure()
	if b.State() != "closed" || !b.Allow() {
		t.Fatal("two failures in a row must not open the breaker")
	}
	b.Failure()
	if b.State() != "open" || b.Allow() {
		t.Fatal("three failures in a row must open it")
	}
}

func TestBreakerHalfOpenAllowsOneTrial(t *testing.T) {
	c := newClock()
	b := NewBreaker(1, time.Second, c.now)
	b.Failure()
	c.advance(999 * time.Millisecond)
	if b.Allow() {
		t.Fatal("still cooling down")
	}
	c.advance(time.Millisecond)
	if b.State() != "half-open" || !b.Allow() {
		t.Fatal("the cooldown has passed: one trial should be allowed")
	}
	if b.Allow() {
		t.Fatal("only one trial at a time")
	}
	b.Success()
	if b.State() != "closed" || !b.Allow() {
		t.Fatal("a successful trial closes the breaker")
	}
}

func TestFailedTrialReopens(t *testing.T) {
	c := newClock()
	b := NewBreaker(5, time.Second, c.now)
	for i := 0; i < 5; i++ {
		b.Failure()
	}
	c.advance(time.Second)
	b.Allow()
	b.Failure()
	if b.State() != "open" || b.Allow() {
		t.Fatal("a failed trial must reopen for a full cooldown")
	}
	c.advance(time.Second)
	if !b.Allow() {
		t.Fatal("and allow another trial afterwards")
	}
}

func pool(c *clock, names ...string) []*Backend {
	out := []*Backend{}
	for _, n := range names {
		out = append(out, &Backend{Name: n, breaker: NewBreaker(1, time.Second, c.now)})
	}
	return out
}

func TestLeastInflightPrefersTheIdleBackend(t *testing.T) {
	c := newClock()
	backends := pool(c, "a", "b", "c")
	backends[0].inflight.Store(5)
	backends[2].inflight.Store(2)
	bal := NewBalancer(backends, "least_inflight")
	for i := 0; i < 10; i++ {
		if got := bal.Pick(map[string]bool{}); got.Name != "b" {
			t.Fatalf("picked %s, want b", got.Name)
		}
	}
}

func TestTiesRotate(t *testing.T) {
	c := newClock()
	bal := NewBalancer(pool(c, "a", "b", "c"), "least_inflight")
	seen := map[string]int{}
	for i := 0; i < 30; i++ {
		seen[bal.Pick(map[string]bool{}).Name]++
	}
	if seen["a"] != 10 || seen["b"] != 10 || seen["c"] != 10 {
		t.Fatalf("idle backends should share evenly: %v", seen)
	}
}

func TestPickSkipsTriedAndOpen(t *testing.T) {
	c := newClock()
	for _, policy := range []string{"least_inflight", "round_robin"} {
		backends := pool(c, "a", "b", "c")
		backends[1].breaker.Failure() // b is open
		bal := NewBalancer(backends, policy)
		for i := 0; i < 10; i++ {
			if got := bal.Pick(map[string]bool{"a": true}); got == nil || got.Name != "c" {
				t.Fatalf("%s: picked %v, want c", policy, got)
			}
		}
		if got := bal.Pick(map[string]bool{"a": true, "c": true}); got != nil {
			t.Fatalf("%s: nothing is left, got %s", policy, got.Name)
		}
	}
}

func TestHalfOpenBackendGetsOneRequest(t *testing.T) {
	c := newClock()
	backends := pool(c, "a")
	backends[0].breaker.Failure()
	c.advance(time.Second)
	bal := NewBalancer(backends, "least_inflight")
	if bal.Pick(map[string]bool{}) == nil {
		t.Fatal("the trial request should be allowed")
	}
	if bal.Pick(map[string]bool{}) != nil {
		t.Fatal("a second request must wait for the trial's outcome")
	}
}

// A known weakness, kept visible: round robin that skips an unavailable backend hands its turn to the
// next one in line, which then gets twice the traffic of the others. The failover experiment shows the cost.
func TestRoundRobinSkipDoublesTheNextBackendsShare(t *testing.T) {
	c := newClock()
	backends := pool(c, "a", "b", "c")
	backends[1].breaker.Failure() // b is open
	bal := NewBalancer(backends, "round_robin")
	seen := map[string]int{}
	for i := 0; i < 300; i++ {
		seen[bal.Pick(map[string]bool{}).Name]++
	}
	if seen["a"] != 100 || seen["c"] != 200 {
		t.Fatalf("shares %v, expected a:100 c:200", seen)
	}
	// Least in-flight has the same bias when everything is idle, and corrects it as soon as requests overlap.
	even := NewBalancer(backends, "least_inflight")
	seen = map[string]int{}
	for i := 0; i < 300; i++ {
		picked := even.Pick(map[string]bool{})
		picked.inflight.Add(1) // requests that have not finished yet
		seen[picked.Name]++
	}
	if seen["a"] != 150 || seen["c"] != 150 {
		t.Fatalf("least_inflight under load: %v, expected an even split", seen)
	}
}
