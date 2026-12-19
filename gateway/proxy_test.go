package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// fake is a model server that answers every prompt with the same pieces.
type fake struct {
	*httptest.Server
	calls  atomic.Int64
	mode   atomic.Value // "ok", "500", "die_after_1", "die_before"
	pieces []string
}

func newFake(t *testing.T, pieces ...string) *fake {
	f := &fake{pieces: pieces}
	f.mode.Store("ok")
	f.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.calls.Add(1)
		mode := f.mode.Load().(string)
		if mode == "500" {
			http.Error(w, "boom", http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		w.WriteHeader(http.StatusOK)
		if mode == "die_before" {
			return
		}
		for i, p := range f.pieces {
			data, _ := json.Marshal(map[string]string{"text": p})
			fmt.Fprintf(w, "data: %s\n\n", data)
			w.(http.Flusher).Flush()
			if mode == "die_after_1" && i == 0 {
				return
			}
		}
		fmt.Fprintf(w, "data: {\"done\": true, \"prompt_tokens\": 3, \"completion_tokens\": %d, \"finish_reason\": \"stop\"}\n\n", len(f.pieces))
	}))
	t.Cleanup(f.Close)
	return f
}

type harness struct {
	gw     *Gateway
	srv    *httptest.Server
	ledger *bytes.Buffer
	clock  *clock
}

func newHarness(t *testing.T, edit func(*Config), fakes ...*fake) *harness {
	tok, err := LoadTokenizer("testdata/merges.txt")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(tok.Close)
	cfg := Config{Keys: map[string]Limits{"k": {}}, Retries: 2}
	cfg.Cache.Capacity = 16
	for i, f := range fakes {
		cfg.Backends = append(cfg.Backends, struct {
			Name string `json:"name"`
			URL  string `json:"url"`
		}{fmt.Sprintf("b%d", i), f.URL})
	}
	if edit != nil {
		edit(&cfg)
	}
	h := &harness{ledger: &bytes.Buffer{}, clock: newClock()}
	h.gw = NewGateway(cfg, tok, h.ledger, h.clock.now)
	h.srv = httptest.NewServer(h.gw.Handler())
	t.Cleanup(h.srv.Close)
	return h
}

func (h *harness) post(t *testing.T, key string, body string) (*http.Response, string) {
	req, _ := http.NewRequest("POST", h.srv.URL+"/v1/completions", strings.NewReader(body))
	if key != "" {
		req.Header.Set("Authorization", "Bearer "+key)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(resp.Body)
	return resp, string(data)
}

func (h *harness) records(t *testing.T) []record {
	out := []record{}
	for _, line := range strings.Split(strings.TrimSpace(h.ledger.String()), "\n") {
		if line == "" {
			continue
		}
		var r record
		if err := json.Unmarshal([]byte(line), &r); err != nil {
			t.Fatalf("ledger line is not JSON: %q", line)
		}
		out = append(out, r)
	}
	return out
}

type reply struct {
	Text    string `json:"text"`
	Cached  bool   `json:"cached"`
	Backend string `json:"backend"`
	Usage   usage  `json:"usage"`
	Error   string `json:"error"`
	Limit   string `json:"limit"`
}

func decode(t *testing.T, body string) reply {
	var r reply
	if err := json.Unmarshal([]byte(body), &r); err != nil {
		t.Fatalf("not JSON: %q", body)
	}
	return r
}

func TestCompletionReturnsTextAndUsage(t *testing.T) {
	h := newHarness(t, nil, newFake(t, " hello", " world"))
	resp, body := h.post(t, "k", `{"prompt": "the service returned", "max_tokens": 8}`)
	r := decode(t, body)
	if resp.StatusCode != 200 || r.Text != " hello world" || r.Cached || r.Backend != "b0" {
		t.Fatalf("%d %+v", resp.StatusCode, r)
	}
	if r.Usage.PromptTokens != 3 || r.Usage.CompletionTokens != 2 || r.Usage.TotalTokens != 5 {
		t.Fatalf("usage %+v", r.Usage)
	}
	recs := h.records(t)
	if len(recs) != 1 || recs[0].Outcome != "ok" || recs[0].PromptTokens != 3 || recs[0].CompletionTokens != 2 || recs[0].Attempts != 1 {
		t.Fatalf("ledger %+v", recs)
	}
}

func TestAuthentication(t *testing.T) {
	f := newFake(t, " x")
	h := newHarness(t, nil, f)
	for _, key := range []string{"", "wrong"} {
		if resp, _ := h.post(t, key, `{"prompt": "hi"}`); resp.StatusCode != 401 {
			t.Fatalf("key %q: status %d", key, resp.StatusCode)
		}
	}
	if f.calls.Load() != 0 {
		t.Fatal("an unauthenticated request reached the model server")
	}
}

func TestBadRequests(t *testing.T) {
	f := newFake(t, " x")
	h := newHarness(t, nil, f)
	for _, body := range []string{`not json`, `{"prompt": "  "}`, `{"prompt": "hi", "max_tokens": -1}`, `{"prompt": "hi", "max_tokens": 100000}`, `{"prompt": "hi", "temperature": 9}`} {
		if resp, _ := h.post(t, "k", body); resp.StatusCode != 400 {
			t.Errorf("%s: status %d", body, resp.StatusCode)
		}
	}
	if f.calls.Load() != 0 {
		t.Fatal("an invalid request reached the model server")
	}
}

func TestStreamingForwardsEveryPieceInOrder(t *testing.T) {
	h := newHarness(t, nil, newFake(t, " a", " b", " c"))
	resp, body := h.post(t, "k", `{"prompt": "hi", "stream": true}`)
	if resp.Header.Get("Content-Type") != "text/event-stream" {
		t.Fatalf("content type %q", resp.Header.Get("Content-Type"))
	}
	events := strings.Split(strings.TrimSpace(body), "\n\n")
	if len(events) != 5 || events[0] != `data: {"text":" a"}` || events[2] != `data: {"text":" c"}` || events[4] != "data: [DONE]" {
		t.Fatalf("events: %q", events)
	}
	if !strings.Contains(events[3], `"done":true`) || !strings.Contains(events[3], `"completion_tokens":3`) {
		t.Fatalf("final event: %s", events[3])
	}
}

func TestCacheHitSkipsTheModelAndCostsNoTokens(t *testing.T) {
	f := newFake(t, " x", " y")
	h := newHarness(t, func(c *Config) { c.Keys["k"] = Limits{TPM: 40} }, f)
	body := `{"prompt": "the service returned", "max_tokens": 8}`
	_, first := h.post(t, "k", body)
	for i := 0; i < 20; i++ { // 20 x (3 + 8) reserved tokens would not fit in 40 a minute
		resp, again := h.post(t, "k", body)
		a, b := decode(t, first), decode(t, again)
		if resp.StatusCode != 200 || !b.Cached || a.Text != b.Text || a.Usage != b.Usage {
			t.Fatalf("repeat %d: %d %+v", i, resp.StatusCode, b)
		}
	}
	if f.calls.Load() != 1 {
		t.Fatalf("the model server was called %d times, want 1", f.calls.Load())
	}
	recs := h.records(t)
	if recs[1].Outcome != "cached" || recs[1].PromptTokens != 0 || recs[1].CompletionTokens != 0 {
		t.Fatalf("a cache hit must be billed nothing: %+v", recs[1])
	}
}

func TestCachedStreamReplaysTheSamePieces(t *testing.T) {
	h := newHarness(t, nil, newFake(t, " a", " b"))
	_, live := h.post(t, "k", `{"prompt": "hi", "stream": true}`)
	_, replay := h.post(t, "k", `{"prompt": "hi", "stream": true}`)
	text := func(s string) string { return strings.Join(strings.Split(s, "\n\n")[:2], "|") }
	if text(live) != text(replay) || !strings.Contains(replay, `"cached":true`) {
		t.Fatalf("live %q\nreplay %q", live, replay)
	}
}

func TestSamplingRequestsAreNeverCached(t *testing.T) {
	f := newFake(t, " x")
	h := newHarness(t, nil, f)
	for i := 0; i < 3; i++ {
		if _, body := h.post(t, "k", `{"prompt": "hi", "temperature": 0.8}`); decode(t, body).Cached {
			t.Fatal("a sampled completion came from the cache")
		}
	}
	if f.calls.Load() != 3 {
		t.Fatalf("calls %d", f.calls.Load())
	}
}

func TestCacheKeyIncludesMaxTokensAndNormalisationIsOptIn(t *testing.T) {
	f := newFake(t, " x")
	h := newHarness(t, nil, f)
	h.post(t, "k", `{"prompt": "hi there", "max_tokens": 4}`)
	h.post(t, "k", `{"prompt": "hi there", "max_tokens": 5}`)
	h.post(t, "k", `{"prompt": "Hi  there", "max_tokens": 4}`)
	if f.calls.Load() != 3 {
		t.Fatalf("exact cache: calls %d, want 3", f.calls.Load())
	}
	f2 := newFake(t, " x")
	h2 := newHarness(t, func(c *Config) { c.Cache.Normalise = true }, f2)
	h2.post(t, "k", `{"prompt": "hi there", "max_tokens": 4}`)
	h2.post(t, "k", `{"prompt": "Hi  there", "max_tokens": 4}`)
	if f2.calls.Load() != 1 {
		t.Fatalf("normalised cache: calls %d, want 1", f2.calls.Load())
	}
}

func TestRequestLimitReturns429WithRetryAfter(t *testing.T) {
	h := newHarness(t, func(c *Config) { c.Keys["k"] = Limits{RPM: 2}; c.Cache.Capacity = 0 }, newFake(t, " x"))
	h.post(t, "k", `{"prompt": "hi"}`)
	h.post(t, "k", `{"prompt": "hi"}`)
	resp, body := h.post(t, "k", `{"prompt": "hi"}`)
	if resp.StatusCode != 429 || resp.Header.Get("Retry-After") != "30" || decode(t, body).Limit != "requests" {
		t.Fatalf("%d retry-after=%q %s", resp.StatusCode, resp.Header.Get("Retry-After"), body)
	}
	h.clock.advance(30 * time.Second)
	if resp, _ := h.post(t, "k", `{"prompt": "hi"}`); resp.StatusCode != 200 {
		t.Fatalf("after waiting: %d", resp.StatusCode)
	}
}

func TestTokenLimitReservesMaxTokensAndRefundsTheUnused(t *testing.T) {
	// "hi" is two tokens. Each request reserves 2 + max_tokens 20 = 22 of the 30 a minute and, because the
	// fake produces two tokens, gets 18 back. Without the refund only one request would fit; with it three
	// do (30 -> 26 -> 22 -> 18), and the fourth cannot reserve 22 from 18.
	f := newFake(t, " x", " y")
	h := newHarness(t, func(c *Config) { c.Keys["k"] = Limits{TPM: 30}; c.Cache.Capacity = 0 }, f)
	for i := 0; i < 3; i++ {
		if resp, body := h.post(t, "k", `{"prompt": "hi", "max_tokens": 20}`); resp.StatusCode != 200 {
			t.Fatalf("request %d refused: %s", i, body)
		}
	}
	resp, body := h.post(t, "k", `{"prompt": "hi", "max_tokens": 20}`)
	if resp.StatusCode != 429 || decode(t, body).Limit != "tokens" {
		t.Fatalf("fourth request: %d %s", resp.StatusCode, body)
	}
	if f.calls.Load() != 3 {
		t.Fatalf("a refused request reached the model server: %d calls", f.calls.Load())
	}
}

func TestFailoverBeforeFirstTokenIsInvisible(t *testing.T) {
	bad, good := newFake(t, " x"), newFake(t, " ok")
	bad.mode.Store("500")
	h := newHarness(t, func(c *Config) { c.Cache.Capacity = 0; c.BreakerFailures = 100 }, bad, good)
	for i := 0; i < 10; i++ {
		resp, body := h.post(t, "k", `{"prompt": "hi", "stream": true}`)
		if resp.StatusCode != 200 || !strings.Contains(body, `{"text":" ok"}`) || strings.Contains(body, "error") {
			t.Fatalf("request %d: %d %s", i, resp.StatusCode, body)
		}
	}
	retried := 0
	for _, r := range h.records(t) {
		if r.Backend != "b1" || r.Outcome != "ok" {
			t.Fatalf("record %+v", r)
		}
		if r.Attempts == 2 {
			retried++
		}
	}
	if retried == 0 {
		t.Fatal("no request was ever retried: the failing backend was never tried")
	}
}

func TestBackendThatDiesBeforeTheFirstTokenIsRetried(t *testing.T) {
	bad, good := newFake(t, " x"), newFake(t, " ok")
	bad.mode.Store("die_before")
	h := newHarness(t, func(c *Config) { c.Cache.Capacity = 0; c.BreakerFailures = 100; c.Balance = "round_robin" }, bad, good)
	for i := 0; i < 4; i++ {
		if resp, body := h.post(t, "k", `{"prompt": "hi"}`); resp.StatusCode != 200 || decode(t, body).Text != " ok" {
			t.Fatalf("%d %s", resp.StatusCode, body)
		}
	}
}

func TestFailureAfterTheFirstTokenIsReportedInTheStreamAndNotRetried(t *testing.T) {
	bad, good := newFake(t, " partial", " never"), newFake(t, " ok")
	bad.mode.Store("die_after_1")
	h := newHarness(t, func(c *Config) { c.Cache.Capacity = 0; c.Backends = c.Backends[:1] }, bad, good)
	resp, body := h.post(t, "k", `{"prompt": "hi", "stream": true}`)
	if resp.StatusCode != 200 || !strings.Contains(body, `{"text":" partial"}`) || !strings.Contains(body, `"error"`) || !strings.HasSuffix(body, "data: [DONE]\n\n") {
		t.Fatalf("%d %q", resp.StatusCode, body)
	}
	if good.calls.Load() != 0 || bad.calls.Load() != 1 {
		t.Fatal("a stream that had started was retried")
	}
	rec := h.records(t)[0]
	if rec.Outcome != "upstream_error" || rec.CompletionTokens != 1 {
		t.Fatalf("the token that was produced must still be billed: %+v", rec)
	}
}

func TestNonStreamingRequestCanBeRetriedAfterPartialOutput(t *testing.T) {
	// Nothing has reached the client of a non-streaming request, so a backend that dies mid-way can be replaced.
	bad, good := newFake(t, " partial", " never"), newFake(t, " ok")
	bad.mode.Store("die_after_1")
	h := newHarness(t, func(c *Config) { c.Cache.Capacity = 0; c.Balance = "round_robin"; c.BreakerFailures = 100 }, bad, good)
	for i := 0; i < 4; i++ {
		if resp, body := h.post(t, "k", `{"prompt": "hi"}`); resp.StatusCode != 200 || decode(t, body).Text != " ok" {
			t.Fatalf("%d %s", resp.StatusCode, body)
		}
	}
}

func TestBreakerStopsCallingADeadBackend(t *testing.T) {
	bad, good := newFake(t, " x"), newFake(t, " ok")
	bad.mode.Store("500")
	h := newHarness(t, func(c *Config) { c.Cache.Capacity = 0; c.BreakerFailures = 2; c.Balance = "round_robin" }, bad, good)
	for i := 0; i < 20; i++ {
		h.post(t, "k", `{"prompt": "hi"}`)
	}
	if bad.calls.Load() != 2 {
		t.Fatalf("the dead backend was called %d times, want 2", bad.calls.Load())
	}
	h.clock.advance(3 * time.Second) // past the cooldown: one trial
	bad.mode.Store("ok")
	for i := 0; i < 6; i++ {
		h.post(t, "k", `{"prompt": "hi"}`)
	}
	if bad.calls.Load() < 4 {
		t.Fatalf("a recovered backend should take traffic again: %d calls", bad.calls.Load())
	}
}

func TestAllBackendsDownRefundsTheReservation(t *testing.T) {
	bad := newFake(t, " x")
	bad.mode.Store("500")
	h := newHarness(t, func(c *Config) { c.Keys["k"] = Limits{TPM: 30}; c.BreakerFailures = 100 }, bad)
	for i := 0; i < 5; i++ { // five failures reserving 22 each would exhaust 30 if nothing were refunded
		resp, body := h.post(t, "k", `{"prompt": "hi", "max_tokens": 20}`)
		if resp.StatusCode != 502 {
			t.Fatalf("request %d: %d %s", i, resp.StatusCode, body)
		}
	}
	bad.mode.Store("ok")
	if resp, body := h.post(t, "k", `{"prompt": "hi", "max_tokens": 20}`); resp.StatusCode != 200 {
		t.Fatalf("failed requests must not use up the token allowance: %d %s", resp.StatusCode, body)
	}
}

func TestNoBackendAvailableIs503(t *testing.T) {
	bad := newFake(t, " x")
	bad.mode.Store("500")
	h := newHarness(t, func(c *Config) { c.BreakerFailures = 1 }, bad)
	h.post(t, "k", `{"prompt": "hi"}`)
	if resp, _ := h.post(t, "k", `{"prompt": "hi"}`); resp.StatusCode != 503 {
		t.Fatalf("status %d, want 503 while the only breaker is open", resp.StatusCode)
	}
}

func TestMetricsAndHealth(t *testing.T) {
	h := newHarness(t, nil, newFake(t, " x", " y"))
	h.post(t, "k", `{"prompt": "the service returned"}`)
	h.post(t, "k", `{"prompt": "the service returned"}`)
	h.post(t, "", `{"prompt": "hi"}`)
	resp, _ := http.Get(h.srv.URL + "/metrics")
	data, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	for _, want := range []string{`gateway_requests_total{outcome="ok"} 1`, `gateway_requests_total{outcome="cached"} 1`, `gateway_requests_total{outcome="unauthorized"} 1`,
		"gateway_prompt_tokens_total 3", "gateway_completion_tokens_total 2", "gateway_cache_tokens_saved_total 5", "gateway_cache_hits_total 1", `gateway_backend_breaker_open{backend="b0"} 0`} {
		if !strings.Contains(string(data), want) {
			t.Errorf("metrics lack %q\n%s", want, data)
		}
	}
	resp, _ = http.Get(h.srv.URL + "/health")
	data, _ = io.ReadAll(resp.Body)
	resp.Body.Close()
	if !strings.Contains(string(data), `"breaker":"closed"`) || !strings.Contains(string(data), `"vocab":474`) {
		t.Fatalf("health: %s", data)
	}
}

func TestTokenizerCountsMatchTheModelServer(t *testing.T) {
	tok, err := LoadTokenizer("testdata/merges.txt")
	if err != nil {
		t.Fatal(err)
	}
	defer tok.Close()
	if n := tok.Count("the service returned"); n != 3 {
		t.Fatalf("count %d, want 3 (one token per trained word)", n)
	}
	if tok.Count("") != 0 || tok.Count("zzzz") != 4 {
		t.Fatal("empty and unseen text")
	}
	if _, err := LoadTokenizer("testdata/absent.txt"); err == nil {
		t.Fatal("a missing merges file must be an error")
	}
}
