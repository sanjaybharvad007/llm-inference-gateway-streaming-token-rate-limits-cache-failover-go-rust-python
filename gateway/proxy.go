package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"net/http"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Config is the gateway's configuration file.
type Config struct {
	Listen   string `json:"listen"`
	Merges   string `json:"merges"` // tokenizer merges file, the one the model servers use
	Backends []struct {
		Name string `json:"name"`
		URL  string `json:"url"`
	} `json:"backends"`
	Keys  map[string]Limits `json:"keys"` // API key -> limits per minute
	Cache struct {
		Capacity   int  `json:"capacity"`
		TTLSeconds int  `json:"ttl_seconds"`
		Normalise  bool `json:"normalise"`
	} `json:"cache"`
	Retries           int    `json:"retries"` // extra attempts on another backend, before anything was sent to the client
	Balance           string `json:"balance"` // least_inflight (default) or round_robin
	BreakerFailures   int    `json:"breaker_failures"`
	BreakerCooldownMS int    `json:"breaker_cooldown_ms"`
	UpstreamTimeoutMS int    `json:"upstream_timeout_ms"`
	Ledger            string `json:"ledger"`       // append one JSON line per request to this file
	ReserveOnly       bool   `json:"reserve_only"` // charge max_tokens and never refund: only for the experiment that shows why not to
	MaxTokensLimit    int    `json:"max_tokens_limit"`
}

func (c *Config) defaults() {
	if c.Balance == "" {
		c.Balance = "least_inflight"
	}
	if c.BreakerFailures == 0 {
		c.BreakerFailures = 3
	}
	if c.BreakerCooldownMS == 0 {
		c.BreakerCooldownMS = 2000
	}
	if c.UpstreamTimeoutMS == 0 {
		c.UpstreamTimeoutMS = 30000
	}
	if c.MaxTokensLimit == 0 {
		c.MaxTokensLimit = 256
	}
	if c.Cache.TTLSeconds == 0 {
		c.Cache.TTLSeconds = 300
	}
}

// Gateway is the HTTP front door for a pool of model servers.
type Gateway struct {
	cfg      Config
	tok      *Tokenizer
	limiter  *Limiter
	cache    *Cache
	balancer *Balancer
	client   *http.Client
	ledger   io.Writer
	ledgerMu sync.Mutex
	now      func() time.Time
	seq      atomic.Int64

	mu       sync.Mutex
	counters map[string]int64
}

func NewGateway(cfg Config, tok *Tokenizer, ledger io.Writer, now func() time.Time) *Gateway {
	cfg.defaults()
	backends := make([]*Backend, 0, len(cfg.Backends))
	for _, b := range cfg.Backends {
		backends = append(backends, &Backend{Name: b.Name, URL: strings.TrimRight(b.URL, "/"), breaker: NewBreaker(cfg.BreakerFailures, time.Duration(cfg.BreakerCooldownMS)*time.Millisecond, now)})
	}
	return &Gateway{cfg: cfg, tok: tok, limiter: NewLimiter(cfg.Keys, now), cache: NewCache(cfg.Cache.Capacity, time.Duration(cfg.Cache.TTLSeconds)*time.Second, now),
		balancer: NewBalancer(backends, cfg.Balance), client: &http.Client{}, ledger: ledger, now: now, counters: map[string]int64{}}
}

func (g *Gateway) count(name string, n int64) {
	g.mu.Lock()
	g.counters[name] += n
	g.mu.Unlock()
}

type completionRequest struct {
	Prompt      string   `json:"prompt"`
	MaxTokens   int      `json:"max_tokens"`
	Temperature *float64 `json:"temperature"`
	Stream      bool     `json:"stream"`
	Seed        int      `json:"seed"`
}

type usage struct {
	PromptTokens     int `json:"prompt_tokens"`
	CompletionTokens int `json:"completion_tokens"`
	TotalTokens      int `json:"total_tokens"`
}

// record is one line of the ledger.
type record struct {
	TS               int64   `json:"ts"`
	ID               string  `json:"id"`
	Key              string  `json:"key"`
	Status           int     `json:"status"`
	Outcome          string  `json:"outcome"` // ok, cached, rate_limited_requests, rate_limited_tokens, no_backend, upstream_error, bad_request, unauthorized
	PromptTokens     int     `json:"prompt_tokens"`
	CompletionTokens int     `json:"completion_tokens"`
	Cached           bool    `json:"cached"`
	Stream           bool    `json:"stream"`
	Backend          string  `json:"backend"`
	Attempts         int     `json:"attempts"`
	TTFTMS           float64 `json:"ttft_ms"` // time to the first token, measured in the gateway
	TotalMS          float64 `json:"total_ms"`
}

func (g *Gateway) log(r *record, began time.Time) {
	r.TS, r.TotalMS = began.UnixMilli(), float64(time.Since(began).Microseconds())/1000
	g.count("requests_"+r.Outcome, 1)
	g.count("prompt_tokens", int64(r.PromptTokens))
	g.count("completion_tokens", int64(r.CompletionTokens))
	if g.ledger == nil {
		return
	}
	line, _ := json.Marshal(r)
	g.ledgerMu.Lock()
	_, _ = g.ledger.Write(append(line, '\n'))
	g.ledgerMu.Unlock()
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
}

func (g *Gateway) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/v1/completions", g.handleCompletions)
	mux.HandleFunc("/health", g.handleHealth)
	mux.HandleFunc("/metrics", g.handleMetrics)
	return mux
}

// sse writes server-sent events to the client, sending the response headers with the first one.
type sse struct {
	w       http.ResponseWriter
	started bool
}

func (s *sse) send(payload any) {
	if !s.started {
		s.w.Header().Set("Content-Type", "text/event-stream")
		s.w.Header().Set("Cache-Control", "no-cache")
		s.w.WriteHeader(http.StatusOK)
		s.started = true
	}
	data, _ := json.Marshal(payload)
	_, _ = fmt.Fprintf(s.w, "data: %s\n\n", data)
	if f, ok := s.w.(http.Flusher); ok {
		f.Flush()
	}
}

func (s *sse) end() {
	_, _ = io.WriteString(s.w, "data: [DONE]\n\n")
	if f, ok := s.w.(http.Flusher); ok {
		f.Flush()
	}
}

func (g *Gateway) handleCompletions(w http.ResponseWriter, r *http.Request) {
	began := time.Now()
	rec := &record{ID: fmt.Sprintf("cmpl-%d", g.seq.Add(1)), Attempts: 0}
	fail := func(status int, outcome, message string, extra map[string]any) {
		rec.Status, rec.Outcome = status, outcome
		body := map[string]any{"error": message}
		for k, v := range extra {
			body[k] = v
		}
		writeJSON(w, status, body)
		g.log(rec, began)
	}
	if r.Method != http.MethodPost {
		fail(http.StatusMethodNotAllowed, "bad_request", "POST only", nil)
		return
	}
	key := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
	if key == "" || !g.limiter.Known(key) {
		fail(http.StatusUnauthorized, "unauthorized", "missing or unknown API key", nil)
		return
	}
	rec.Key = key
	var req completionRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&req); err != nil {
		fail(http.StatusBadRequest, "bad_request", "body must be JSON: "+err.Error(), nil)
		return
	}
	temperature := 0.0
	if req.Temperature != nil {
		temperature = *req.Temperature
	}
	if req.MaxTokens == 0 {
		req.MaxTokens = 32
	}
	switch {
	case strings.TrimSpace(req.Prompt) == "":
		fail(http.StatusBadRequest, "bad_request", "prompt must not be empty", nil)
		return
	case req.MaxTokens < 1 || req.MaxTokens > g.cfg.MaxTokensLimit:
		fail(http.StatusBadRequest, "bad_request", fmt.Sprintf("max_tokens must be 1..%d", g.cfg.MaxTokensLimit), nil)
		return
	case temperature < 0 || temperature > 2 || math.IsNaN(temperature):
		fail(http.StatusBadRequest, "bad_request", "temperature must be 0..2", nil)
		return
	}
	rec.Stream = req.Stream
	rec.PromptTokens = g.tok.Count(req.Prompt)

	limited := func(which string, wait time.Duration) {
		seconds := int(math.Ceil(wait.Seconds()))
		w.Header().Set("Retry-After", fmt.Sprint(max(seconds, 1)))
		fail(http.StatusTooManyRequests, "rate_limited_"+which, "rate limit exceeded: "+which+" per minute", map[string]any{"limit": which, "retry_after_seconds": wait.Seconds()})
	}
	if ok, wait := g.limiter.TakeRequest(key); !ok {
		rec.PromptTokens = 0
		limited("requests", wait)
		return
	}

	// Deterministic requests can be answered from the cache. A hit costs no model tokens.
	cacheable := temperature == 0
	cacheKey := ""
	if cacheable {
		prompt := req.Prompt
		if g.cfg.Cache.Normalise {
			prompt = Normalise(prompt)
		}
		cacheKey = fmt.Sprintf("%d\x00%s", req.MaxTokens, prompt)
		if hit := g.cache.Get(cacheKey); hit != nil {
			rec.Status, rec.Outcome, rec.Cached, rec.Backend, rec.CompletionTokens, rec.PromptTokens = 200, "cached", true, hit.Backend, 0, 0
			g.count("cache_tokens_saved", int64(hit.PromptTokens+hit.CompletionTokens))
			g.respond(w, req.Stream, rec.ID, hit, true)
			g.log(rec, began)
			return
		}
	}

	reserved := rec.PromptTokens + req.MaxTokens
	if ok, wait := g.limiter.TakeTokens(key, reserved); !ok {
		rec.PromptTokens = 0
		limited("tokens", wait)
		return
	}

	stream := &sse{w: w}
	result, backend, attempts, ttft, err := g.generate(r.Context(), req, temperature, stream)
	rec.Attempts, rec.TTFTMS = attempts, ttft
	if backend != nil {
		rec.Backend = backend.Name
	}
	if err != nil {
		used := 0
		if result != nil {
			used = rec.PromptTokens + result.CompletionTokens // what the model already produced has been spent
			rec.CompletionTokens = result.CompletionTokens
		} else {
			rec.PromptTokens = 0
		}
		g.limiter.RefundTokens(key, reserved-used)
		outcome, status := "upstream_error", http.StatusBadGateway
		if errors.Is(err, errNoBackend) {
			outcome, status = "no_backend", http.StatusServiceUnavailable
		}
		rec.Status, rec.Outcome = status, outcome
		if stream.started { // the response has begun: the error can only be reported inside the stream
			stream.send(map[string]any{"error": err.Error()})
			stream.end()
		} else {
			writeJSON(w, status, map[string]any{"error": err.Error()})
		}
		g.log(rec, began)
		return
	}
	if !g.cfg.ReserveOnly {
		g.limiter.RefundTokens(key, req.MaxTokens-result.CompletionTokens)
	}
	rec.Status, rec.Outcome, rec.CompletionTokens = 200, "ok", result.CompletionTokens
	if cacheable {
		g.cache.Put(cacheKey, result)
	}
	if req.Stream {
		stream.send(map[string]any{"done": true, "id": rec.ID, "cached": false, "backend": result.Backend, "finish_reason": result.FinishReason,
			"usage": usage{result.PromptTokens, result.CompletionTokens, result.PromptTokens + result.CompletionTokens}})
		stream.end()
	} else {
		g.respond(w, false, rec.ID, result, false)
	}
	g.log(rec, began)
}

// respond sends a complete result: as JSON, or replayed as a stream (for cache hits).
func (g *Gateway) respond(w http.ResponseWriter, stream bool, id string, c *Completion, cached bool) {
	u := usage{c.PromptTokens, c.CompletionTokens, c.PromptTokens + c.CompletionTokens}
	if !stream {
		writeJSON(w, http.StatusOK, map[string]any{"id": id, "text": c.Text(), "usage": u, "cached": cached, "backend": c.Backend, "finish_reason": c.FinishReason})
		return
	}
	s := &sse{w: w}
	for _, piece := range c.Pieces {
		s.send(map[string]string{"text": piece})
	}
	s.send(map[string]any{"done": true, "id": id, "cached": cached, "backend": c.Backend, "finish_reason": c.FinishReason, "usage": u})
	s.end()
}

var errNoBackend = errors.New("no model server is available")

// generate runs the request on a backend, moving to another one if an attempt fails before anything has
// been sent to the client. Once the first token has gone out, a failure cannot be hidden by a retry: the
// client would see the beginning twice.
func (g *Gateway) generate(ctx context.Context, req completionRequest, temperature float64, out *sse) (*Completion, *Backend, int, float64, error) {
	body, _ := json.Marshal(map[string]any{"prompt": req.Prompt, "max_tokens": req.MaxTokens, "temperature": temperature, "seed": req.Seed})
	tried := map[string]bool{}
	var lastErr error
	var last *Backend
	began := time.Now()
	for attempt := 1; attempt <= 1+g.cfg.Retries; attempt++ {
		backend := g.balancer.Pick(tried)
		if backend == nil {
			if lastErr == nil {
				lastErr = errNoBackend
			}
			return nil, last, attempt - 1, 0, lastErr
		}
		tried[backend.Name], last = true, backend
		result, ttft, started, err := g.attempt(ctx, backend, body, req.Stream, out, began)
		if err == nil {
			backend.breaker.Success()
			backend.ok.Add(1)
			return result, backend, attempt, ttft, nil
		}
		if ctx.Err() == nil { // a client that hung up says nothing about the backend's health
			backend.breaker.Failure()
			backend.failed.Add(1)
		}
		lastErr = fmt.Errorf("%s: %w", backend.Name, err)
		if started || ctx.Err() != nil {
			return result, backend, attempt, ttft, lastErr
		}
		g.count("retries", 1)
	}
	return nil, last, 1 + g.cfg.Retries, 0, lastErr
}

// attempt makes one call. `started` reports whether any token reached the client.
func (g *Gateway) attempt(ctx context.Context, backend *Backend, body []byte, streaming bool, out *sse, began time.Time) (*Completion, float64, bool, error) {
	backend.inflight.Add(1)
	defer backend.inflight.Add(-1)
	ctx, cancel := context.WithTimeout(ctx, time.Duration(g.cfg.UpstreamTimeoutMS)*time.Millisecond)
	defer cancel()
	request, _ := http.NewRequestWithContext(ctx, http.MethodPost, backend.URL+"/generate", bytes.NewReader(body))
	request.Header.Set("Content-Type", "application/json")
	resp, err := g.client.Do(request)
	if err != nil {
		return nil, 0, false, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
		return nil, 0, false, fmt.Errorf("status %d", resp.StatusCode)
	}
	result := &Completion{Backend: backend.Name}
	ttft, started := 0.0, false
	scanner := bufio.NewScanner(resp.Body)
	scanner.Buffer(make([]byte, 64*1024), 1<<20)
	for scanner.Scan() {
		line := scanner.Text()
		if !strings.HasPrefix(line, "data: ") {
			continue
		}
		var event struct {
			Text             *string `json:"text"`
			Done             bool    `json:"done"`
			PromptTokens     int     `json:"prompt_tokens"`
			CompletionTokens int     `json:"completion_tokens"`
			FinishReason     string  `json:"finish_reason"`
		}
		if err := json.Unmarshal([]byte(line[6:]), &event); err != nil {
			return result, ttft, started, fmt.Errorf("malformed event from model server: %v", err)
		}
		if event.Done {
			result.PromptTokens, result.CompletionTokens, result.FinishReason = event.PromptTokens, event.CompletionTokens, event.FinishReason
			return result, ttft, started, nil
		}
		if event.Text != nil {
			if len(result.Pieces) == 0 {
				ttft = float64(time.Since(began).Microseconds()) / 1000
			}
			result.Pieces = append(result.Pieces, *event.Text)
			result.CompletionTokens = len(result.Pieces) // a lower bound until the final event arrives
			if streaming {
				out.send(map[string]string{"text": *event.Text})
				started = true
			}
		}
	}
	if err := scanner.Err(); err != nil {
		return result, ttft, started, err
	}
	return result, ttft, started, errors.New("the model server closed the stream before finishing")
}

func (g *Gateway) handleHealth(w http.ResponseWriter, r *http.Request) {
	backends := []map[string]any{}
	for _, b := range g.balancer.backends {
		backends = append(backends, map[string]any{"name": b.Name, "breaker": b.breaker.State(), "in_flight": b.inflight.Load(), "ok": b.ok.Load(), "failed": b.failed.Load()})
	}
	writeJSON(w, http.StatusOK, map[string]any{"status": "ok", "backends": backends, "cache_entries": g.cache.Len(), "vocab": g.tok.VocabSize()})
}

func (g *Gateway) handleMetrics(w http.ResponseWriter, r *http.Request) {
	var b strings.Builder
	g.mu.Lock()
	names := make([]string, 0, len(g.counters))
	for name := range g.counters {
		names = append(names, name)
	}
	sort.Strings(names)
	b.WriteString("# TYPE gateway_requests_total counter\n")
	for _, name := range names {
		if outcome, ok := strings.CutPrefix(name, "requests_"); ok {
			fmt.Fprintf(&b, "gateway_requests_total{outcome=%q} %d\n", outcome, g.counters[name])
		}
	}
	for _, name := range names {
		if !strings.HasPrefix(name, "requests_") {
			fmt.Fprintf(&b, "# TYPE gateway_%s_total counter\ngateway_%s_total %d\n", name, name, g.counters[name])
		}
	}
	g.mu.Unlock()
	fmt.Fprintf(&b, "# TYPE gateway_cache_hits_total counter\ngateway_cache_hits_total %d\n# TYPE gateway_cache_misses_total counter\ngateway_cache_misses_total %d\n", atomic.LoadInt64(&g.cache.Hits), atomic.LoadInt64(&g.cache.Misses))
	b.WriteString("# TYPE gateway_backend_breaker_open gauge\n")
	for _, be := range g.balancer.backends {
		open := 0
		if be.breaker.State() != "closed" {
			open = 1
		}
		fmt.Fprintf(&b, "gateway_backend_breaker_open{backend=%q} %d\n", be.Name, open)
	}
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	_, _ = io.WriteString(w, b.String())
}
