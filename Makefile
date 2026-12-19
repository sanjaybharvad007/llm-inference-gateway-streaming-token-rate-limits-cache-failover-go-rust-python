# `make build` compiles the tokenizer (Rust), the gateway (Go) and the Java client into build/.
OS := $(shell uname -s)
EXT := $(if $(filter Darwin,$(OS)),dylib,so)

.PHONY: build tokenizer gateway java model test experiments report clean

build: tokenizer gateway java

tokenizer:                   ## Rust -> build/libbpetok and build/bpetok
	cd tokenizer && cargo build --release
	mkdir -p build && cp tokenizer/target/release/libbpetok.$(EXT) tokenizer/target/release/bpetok build/

gateway: tokenizer           ## Go (cgo, links the tokenizer) -> build/gateway
	cd gateway && go build -o ../build/gateway .

java:                        ## Java client and its test program -> build/java
	mkdir -p build/java
	javac -d build/java sdk/java/src/gatewayclient/*.java

model: tokenizer             ## train the tokenizer and the model into artifacts/model
	PYTHONPATH=backend python -m llmserve.build artifacts/model

test: build
	cd tokenizer && cargo test --release
	cd gateway && go vet ./... && go test ./...
	cd sdk/typescript && node --test test/*.test.ts
	java -cp build/java gatewayclient.ClientTest
	python -m pytest -q

experiments: build
	python experiments/run_all.py

report:
	python scripts/report.py

clean:
	rm -rf build artifacts tokenizer/target
