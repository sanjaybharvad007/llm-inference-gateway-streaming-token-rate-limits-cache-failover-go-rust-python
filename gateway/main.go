// gateway -config gateway.json
//
// See docs/configuration.md for the configuration file.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"io"
	"log"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"
)

func main() {
	path := flag.String("config", "gateway.json", "configuration file")
	flag.Parse()
	raw, err := os.ReadFile(*path)
	if err != nil {
		log.Fatal(err)
	}
	var cfg Config
	if err := json.Unmarshal(raw, &cfg); err != nil {
		log.Fatalf("%s: %v", *path, err)
	}
	if len(cfg.Backends) == 0 || len(cfg.Keys) == 0 {
		log.Fatal("the configuration needs at least one backend and one API key")
	}
	tok, err := LoadTokenizer(cfg.Merges)
	if err != nil {
		log.Fatal(err)
	}
	var ledger io.Writer
	if cfg.Ledger != "" {
		f, err := os.OpenFile(cfg.Ledger, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
		if err != nil {
			log.Fatal(err)
		}
		defer f.Close()
		ledger = f
	}
	gateway := NewGateway(cfg, tok, ledger, time.Now)
	if cfg.Listen == "" {
		cfg.Listen = "127.0.0.1:8080"
	}
	server := &http.Server{Addr: cfg.Listen, Handler: gateway.Handler(), ReadHeaderTimeout: 5 * time.Second}
	stop, done := make(chan os.Signal, 1), make(chan struct{})
	signal.Notify(stop, syscall.SIGINT, syscall.SIGTERM)
	go func() {
		<-stop
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_ = server.Shutdown(ctx) // let streams in progress finish
		close(done)
	}()
	log.Printf("gateway listening on %s: %d backends, %d keys, vocabulary %d", cfg.Listen, len(cfg.Backends), len(cfg.Keys), tok.VocabSize())
	if err := server.ListenAndServe(); err != http.ErrServerClosed {
		log.Fatal(err)
	}
	<-done
}
