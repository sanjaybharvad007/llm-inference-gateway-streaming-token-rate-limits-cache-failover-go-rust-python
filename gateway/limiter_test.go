package main

import (
	"testing"
	"time"
)

type clock struct{ t time.Time }

func (c *clock) now() time.Time          { return c.t }
func (c *clock) advance(d time.Duration) { c.t = c.t.Add(d) }
func newClock() *clock                   { return &clock{time.Unix(1_700_000_000, 0)} }

func TestBucketStartsFullAndRefills(t *testing.T) {
	c := newClock()
	b := newBucket(60, c.now()) // one per second
	for i := 0; i < 60; i++ {
		if ok, _ := b.take(1, c.now()); !ok {
			t.Fatalf("take %d refused from a full bucket", i)
		}
	}
	ok, wait := b.take(1, c.now())
	if ok || wait != time.Second {
		t.Fatalf("empty bucket: ok=%v wait=%v, want refusal and 1s", ok, wait)
	}
	c.advance(time.Second)
	if ok, _ := b.take(1, c.now()); !ok {
		t.Fatal("one second should refill one token")
	}
}

func TestBucketNeverExceedsCapacity(t *testing.T) {
	c := newClock()
	b := newBucket(10, c.now())
	c.advance(time.Hour)
	b.give(100, c.now())
	if ok, _ := b.take(11, c.now()); ok {
		t.Fatal("took more than the capacity")
	}
	if ok, _ := b.take(10, c.now()); !ok {
		t.Fatal("a full bucket should hold exactly its capacity")
	}
}

func TestRefusalTakesNothing(t *testing.T) {
	c := newClock()
	b := newBucket(10, c.now())
	b.take(8, c.now())
	if ok, _ := b.take(5, c.now()); ok {
		t.Fatal("5 from 2 should be refused")
	}
	if ok, _ := b.take(2, c.now()); !ok {
		t.Fatal("the refused request must not have consumed the remaining 2")
	}
}

func TestOversizedRequestWaitsAMinute(t *testing.T) {
	c := newClock()
	b := newBucket(10, c.now())
	if ok, wait := b.take(11, c.now()); ok || wait != time.Minute {
		t.Fatalf("ok=%v wait=%v", ok, wait)
	}
}

func TestLimiterKeysAreIndependent(t *testing.T) {
	c := newClock()
	l := NewLimiter(map[string]Limits{"a": {RPM: 2}, "b": {RPM: 2}, "free": {}}, c.now)
	l.TakeRequest("a")
	l.TakeRequest("a")
	if ok, _ := l.TakeRequest("a"); ok {
		t.Fatal("a should be out of requests")
	}
	if ok, _ := l.TakeRequest("b"); !ok {
		t.Fatal("b must not be affected by a")
	}
	for i := 0; i < 1000; i++ {
		if ok, _ := l.TakeRequest("free"); !ok {
			t.Fatal("a zero limit means unlimited")
		}
	}
	if l.Known("nobody") || !l.Known("free") {
		t.Fatal("Known is wrong")
	}
}

func TestTokenReservationAndRefund(t *testing.T) {
	c := newClock()
	l := NewLimiter(map[string]Limits{"a": {TPM: 100}}, c.now)
	if ok, _ := l.TakeTokens("a", 80); !ok {
		t.Fatal("reservation refused")
	}
	if ok, _ := l.TakeTokens("a", 30); ok {
		t.Fatal("only 20 are left")
	}
	l.RefundTokens("a", 50) // the completion was shorter than reserved
	if ok, _ := l.TakeTokens("a", 70); !ok {
		t.Fatal("refunded tokens should be usable")
	}
	l.RefundTokens("a", -5) // ignored
	if ok, _ := l.TakeTokens("a", 1); ok {
		t.Fatal("a negative refund must not add tokens")
	}
}

func TestLongRunAdmitsTheConfiguredRate(t *testing.T) {
	c := newClock()
	l := NewLimiter(map[string]Limits{"a": {RPM: 120}}, c.now)
	admitted := 0
	for i := 0; i < 10*60*10; i++ { // ten minutes, ten attempts a second
		if ok, _ := l.TakeRequest("a"); ok {
			admitted++
		}
		c.advance(100 * time.Millisecond)
	}
	// 120 at the start (the full bucket) plus 120 a minute for ten minutes.
	if admitted < 1318 || admitted > 1320 {
		t.Fatalf("admitted %d, want about 1320", admitted)
	}
}
