package gatewayclient;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Tests without a test framework: `java -cp build/java gatewayclient.ClientTest`.
 * Exits non-zero if any check fails. The server here is the JDK's built-in one, playing the gateway.
 */
public final class ClientTest {
    private static int passed = 0;
    private static final List<String> failures = new ArrayList<>();

    private interface Body {
        void run() throws Exception;
    }

    private static void test(String name, Body body) {
        try {
            body.run();
            passed++;
        } catch (Throwable t) {
            failures.add(name + ": " + t);
        }
    }

    private static void check(boolean condition, String what) {
        if (!condition) throw new AssertionError(what);
    }

    private interface Responder {
        void respond(HttpExchange exchange, String requestBody) throws IOException;
    }

    private static void withServer(Responder responder, java.util.function.Consumer<String> run) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/completions", exchange -> {
            String body = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
            try {
                responder.respond(exchange, body);
            } finally {
                exchange.close();
            }
        });
        server.start();
        try {
            run.accept("http://127.0.0.1:" + server.getAddress().getPort());
        } finally {
            server.stop(0);
        }
    }

    private static void send(HttpExchange exchange, int status, String contentType, String body) throws IOException {
        byte[] data = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", contentType);
        exchange.sendResponseHeaders(status, data.length);
        exchange.getResponseBody().write(data);
    }

    private static final String USAGE = "\"usage\":{\"prompt_tokens\":3,\"completion_tokens\":2,\"total_tokens\":5}";

    public static void main(String[] args) throws Exception {
        test("json: nested values and escapes", () -> {
            Map<String, Object> m = Json.object("{\"a\": [1, 2.5, -3e2], \"b\": {\"c\": null, \"d\": true}, \"e\": \"x\\n\\\"y\\u00e9\"}");
            check(m.get("a").equals(List.of(1.0, 2.5, -300.0)), "array");
            check(((Map<?, ?>) m.get("b")).get("c") == null && ((Map<?, ?>) m.get("b")).get("d").equals(true), "object");
            check(m.get("e").equals("x\n\"y\u00e9"), "string escapes");
        });
        test("json: malformed input is rejected", () -> {
            for (String bad : new String[] {"", "{", "{\"a\" 1}", "[1,]", "\"open", "{} extra", "nul"}) {
                try {
                    Json.parse(bad);
                    throw new AssertionError("accepted " + bad);
                } catch (IllegalArgumentException expected) {
                    // good
                }
            }
        });
        test("json: quote round-trips through parse", () -> {
            String nasty = "tab\t quote\" backslash\\ newline\n bell\u0007 é 日本";
            check(Json.parse(Json.quote(nasty)).equals(nasty), "round trip");
        });
        test("complete: sends key and body, reads the completion", () -> {
            AtomicReference<String> seen = new AtomicReference<>();
            AtomicReference<String> auth = new AtomicReference<>();
            withServer((exchange, body) -> {
                seen.set(body);
                auth.set(exchange.getRequestHeaders().getFirst("Authorization"));
                send(exchange, 200, "application/json", "{\"id\":\"cmpl-1\",\"text\":\" there\"," + USAGE + ",\"cached\":true,\"backend\":\"b0\",\"finish_reason\":\"stop\"}");
            }, url -> {
                Completion c = new GatewayClient(url + "/", "team-a").complete("say \"hi\"", 7, 0.0);
                check(c.text().equals(" there") && c.cached() && c.backend().equals("b0") && c.finishReason().equals("stop"), "fields: " + c);
                check(c.promptTokens() == 3 && c.completionTokens() == 2 && c.totalTokens() == 5, "usage: " + c);
            });
            check("Bearer team-a".equals(auth.get()), "authorization header");
            Map<String, Object> sent = Json.object(seen.get());
            check(sent.get("prompt").equals("say \"hi\"") && sent.get("max_tokens").equals(7.0) && sent.get("stream").equals(false), "request body: " + seen.get());
        });
        test("stream: pieces arrive in order, then the final usage", () -> {
            List<String> pieces = new ArrayList<>();
            withServer((exchange, body) -> send(exchange, 200, "text/event-stream",
                    "data: {\"text\":\" a\"}\n\ndata: {\"text\":\" b\"}\n\ndata: {\"done\":true,\"id\":\"cmpl-2\",\"cached\":false,\"backend\":\"b1\",\"finish_reason\":\"length\"," + USAGE + "}\n\ndata: [DONE]\n\n"),
                    url -> {
                        Completion c = new GatewayClient(url, "k").stream("hi", 4, 0.0, pieces::add);
                        check(c.text().equals(" a b") && c.completionTokens() == 2 && c.backend().equals("b1") && !c.cached(), "completion: " + c);
                    });
            check(pieces.equals(List.of(" a", " b")), "pieces: " + pieces);
        });
        test("stream: an error event carries the partial text", () -> {
            withServer((exchange, body) -> send(exchange, 200, "text/event-stream", "data: {\"text\":\" partial\"}\n\ndata: {\"error\":\"b0: reset\"}\n\ndata: [DONE]\n\n"), url -> {
                try {
                    new GatewayClient(url, "k").stream("hi", 4, 0.0, p -> { });
                    throw new AssertionError("no exception");
                } catch (GatewayException.StreamInterrupted e) {
                    check(e.partial.equals(" partial") && e.getMessage().contains("reset"), "partial: " + e.partial);
                }
            });
        });
        test("stream: closing without a final event is an error", () -> {
            withServer((exchange, body) -> send(exchange, 200, "text/event-stream", "data: {\"text\":\" cut\"}\n\n"), url -> {
                try {
                    new GatewayClient(url, "k").stream("hi", 4, 0.0, p -> { });
                    throw new AssertionError("no exception");
                } catch (GatewayException.StreamInterrupted e) {
                    check(e.partial.equals(" cut"), "partial: " + e.partial);
                }
            });
        });
        test("429: becomes RateLimited with the limit and the wait, streaming or not", () -> {
            withServer((exchange, body) -> send(exchange, 429, "application/json", "{\"error\":\"rate limit exceeded\",\"limit\":\"tokens\",\"retry_after_seconds\":7.5}"), url -> {
                for (boolean streaming : new boolean[] {false, true}) {
                    try {
                        if (streaming) new GatewayClient(url, "k").stream("hi", 4, 0.0, p -> { });
                        else new GatewayClient(url, "k").complete("hi", 4, 0.0);
                        throw new AssertionError("no exception");
                    } catch (GatewayException.RateLimited e) {
                        check(e.limit.equals("tokens") && e.retryAfterSeconds == 7.5 && e.status == 429, "fields");
                    }
                }
            });
        });
        test("other errors: status is kept, JSON body or not", () -> {
            withServer((exchange, body) -> send(exchange, 502, "text/html", "<html>bad gateway</html>"), url -> {
                try {
                    new GatewayClient(url, "k").complete("hi", 4, 0.0);
                    throw new AssertionError("no exception");
                } catch (GatewayException e) {
                    check(e.status == 502 && e.getMessage().equals("HTTP 502"), e.getMessage());
                }
            });
            try {
                new GatewayClient("http://127.0.0.1:1", "k").complete("hi", 4, 0.0);
                throw new AssertionError("no exception");
            } catch (GatewayException e) {
                check(e.status == 0, "an unreachable gateway has no status");
            }
        });

        System.out.println(passed + " passed, " + failures.size() + " failed");
        failures.forEach(f -> System.out.println("FAILED " + f));
        System.exit(failures.isEmpty() ? 0 : 1);
    }
}
