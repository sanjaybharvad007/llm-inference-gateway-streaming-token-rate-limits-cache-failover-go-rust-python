# Not built or run while writing this project (no Docker daemon was available); see the README.
FROM rust:1.83 AS tokenizer
WORKDIR /src/tokenizer
COPY tokenizer/ .
RUN cargo build --release

FROM golang:1.24 AS gateway
WORKDIR /src
COPY tokenizer/bpetok.h tokenizer/bpetok.h
COPY --from=tokenizer /src/tokenizer/target/release/libbpetok.so build/libbpetok.so
COPY gateway/ gateway/
RUN cd gateway && go build -o /out/gateway .

FROM debian:bookworm-slim
COPY --from=tokenizer /src/tokenizer/target/release/libbpetok.so /src/build/libbpetok.so
COPY --from=gateway /out/gateway /usr/local/bin/gateway
# The binary looks for the library where it was linked: /src/build.
EXPOSE 8080
ENTRYPOINT ["gateway", "-config", "/etc/gateway.json"]
