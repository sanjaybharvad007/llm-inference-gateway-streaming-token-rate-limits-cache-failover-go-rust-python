package main

import (
	"testing"
	"time"
)

func TestCacheHitMissAndCounters(t *testing.T) {
	c := newClock()
	cache := NewCache(2, time.Minute, c.now)
	if cache.Get("a") != nil {
		t.Fatal("empty cache returned something")
	}
	cache.Put("a", &Completion{Pieces: []string{"x", "y"}})
	if got := cache.Get("a"); got == nil || got.Text() != "xy" {
		t.Fatalf("got %+v", got)
	}
	if cache.Hits != 1 || cache.Misses != 1 {
		t.Fatalf("hits %d misses %d", cache.Hits, cache.Misses)
	}
}

func TestCacheEvictsLeastRecentlyUsed(t *testing.T) {
	c := newClock()
	cache := NewCache(2, time.Minute, c.now)
	cache.Put("a", &Completion{})
	cache.Put("b", &Completion{})
	cache.Get("a") // a is now the most recent
	cache.Put("c", &Completion{})
	if cache.Get("b") != nil {
		t.Fatal("b should have been evicted")
	}
	if cache.Get("a") == nil || cache.Get("c") == nil || cache.Len() != 2 {
		t.Fatal("a and c should remain")
	}
}

func TestCacheEntriesExpire(t *testing.T) {
	c := newClock()
	cache := NewCache(2, time.Minute, c.now)
	cache.Put("a", &Completion{})
	c.advance(59 * time.Second)
	if cache.Get("a") == nil {
		t.Fatal("expired early")
	}
	c.advance(2 * time.Second)
	if cache.Get("a") != nil || cache.Len() != 0 {
		t.Fatal("should have expired and been removed")
	}
}

func TestPutReplacesAndRefreshes(t *testing.T) {
	c := newClock()
	cache := NewCache(2, time.Minute, c.now)
	cache.Put("a", &Completion{Pieces: []string{"old"}})
	c.advance(50 * time.Second)
	cache.Put("a", &Completion{Pieces: []string{"new"}})
	c.advance(50 * time.Second)
	if got := cache.Get("a"); got == nil || got.Text() != "new" || cache.Len() != 1 {
		t.Fatalf("got %+v", got)
	}
}

func TestZeroCapacityCacheStoresNothing(t *testing.T) {
	cache := NewCache(0, time.Minute, time.Now)
	cache.Put("a", &Completion{})
	if cache.Get("a") != nil || cache.Len() != 0 {
		t.Fatal("a disabled cache must stay empty")
	}
	var none *Cache
	none.Put("a", &Completion{})
	if none.Get("a") != nil || none.Len() != 0 {
		t.Fatal("a nil cache must be usable")
	}
}

func TestNormalise(t *testing.T) {
	cases := map[string]string{
		"  The  Service\treturned \n": "the service returned",
		"already normal":              "already normal",
		"":                            "",
		"ÀB  c":                       "àb c",
	}
	for in, want := range cases {
		if got := Normalise(in); got != want {
			t.Errorf("Normalise(%q) = %q, want %q", in, got, want)
		}
	}
}
