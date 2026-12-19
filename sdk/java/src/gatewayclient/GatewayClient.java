package gatewayclient;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Iterator;
import java.util.Map;
import java.util.function.Consumer;
import java.util.stream.Stream;

/**
 * Client for the gateway's /v1/completions endpoint, on java.net.http.
 *
 * <pre>
 * GatewayClient client = new GatewayClient("http://127.0.0.1:8080", "team-a");
 * Completion c = client.stream("the service", 16, 0.0, System.out::print);
 * </pre>
 */
public final class GatewayClient {
    private final String baseUrl;
    private final String apiKey;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();

    public GatewayClient(String baseUrl, String apiKey) {
        this.baseUrl = baseUrl.replaceAll("/+$", "");
        this.apiKey = apiKey;
    }

    private HttpRequest request(String prompt, int maxTokens, double temperature, boolean stream) {
        String body = "{\"prompt\":" + Json.quote(prompt) + ",\"max_tokens\":" + maxTokens + ",\"temperature\":" + temperature + ",\"stream\":" + stream + "}";
        return HttpRequest.newBuilder(URI.create(baseUrl + "/v1/completions"))
                .header("Content-Type", "application/json")
                .header("Authorization", "Bearer " + apiKey)
                .timeout(Duration.ofSeconds(60))
                .POST(HttpRequest.BodyPublishers.ofString(body, StandardCharsets.UTF_8))
                .build();
    }

    private static GatewayException failure(int status, String body) {
        Map<String, Object> detail = Map.of();
        try {
            detail = Json.object(body);
        } catch (IllegalArgumentException notJson) {
            // report the status alone
        }
        String message = detail.get("error") instanceof String s ? s : "HTTP " + status;
        if (status == 429) {
            double wait = detail.get("retry_after_seconds") instanceof Number n ? n.doubleValue() : 1.0;
            return new GatewayException.RateLimited(message, String.valueOf(detail.getOrDefault("limit", "requests")), wait);
        }
        return new GatewayException(status, message);
    }

    /** Waits for the whole completion. */
    public Completion complete(String prompt, int maxTokens, double temperature) {
        try {
            HttpResponse<String> response = http.send(request(prompt, maxTokens, temperature, false), HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
            if (response.statusCode() != 200) throw failure(response.statusCode(), response.body());
            Map<String, Object> body = Json.object(response.body());
            return Completion.from(body, String.valueOf(body.get("text")));
        } catch (java.io.IOException e) {
            throw new GatewayException(0, "cannot reach the gateway: " + e.getMessage());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new GatewayException(0, "interrupted");
        }
    }

    /** Calls onPiece for each piece of text as it arrives and returns the finished completion. */
    public Completion stream(String prompt, int maxTokens, double temperature, Consumer<String> onPiece) {
        StringBuilder text = new StringBuilder();
        try {
            HttpResponse<Stream<String>> response = http.send(request(prompt, maxTokens, temperature, true), HttpResponse.BodyHandlers.ofLines());
            if (response.statusCode() != 200) {
                throw failure(response.statusCode(), String.join("\n", (Iterable<String>) response.body()::iterator));
            }
            try (Stream<String> lines = response.body()) {
                Iterator<String> it = lines.iterator();
                while (it.hasNext()) {
                    String line = it.next();
                    if (!line.startsWith("data: ")) continue;
                    String data = line.substring(6);
                    if (data.equals("[DONE]")) break;
                    Map<String, Object> event = Json.object(data);
                    if (event.get("error") instanceof String message) throw new GatewayException.StreamInterrupted(message, text.toString());
                    if (Boolean.TRUE.equals(event.get("done"))) return Completion.from(event, text.toString());
                    if (event.get("text") instanceof String piece) {
                        text.append(piece);
                        onPiece.accept(piece);
                    }
                }
            }
            throw new GatewayException.StreamInterrupted("the connection closed before the stream finished", text.toString());
        } catch (java.io.IOException | java.io.UncheckedIOException e) {
            throw new GatewayException.StreamInterrupted("connection lost: " + e.getMessage(), text.toString());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new GatewayException(0, "interrupted");
        }
    }
}
