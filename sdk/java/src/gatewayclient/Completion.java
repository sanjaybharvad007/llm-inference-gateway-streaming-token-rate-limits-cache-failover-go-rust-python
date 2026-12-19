package gatewayclient;

import java.util.Map;

/** A finished completion with its token usage. */
public record Completion(String id, String text, int promptTokens, int completionTokens, boolean cached, String backend, String finishReason) {

    public int totalTokens() {
        return promptTokens + completionTokens;
    }

    @SuppressWarnings("unchecked")
    static Completion from(Map<String, Object> body, String text) {
        Map<String, Object> usage = (Map<String, Object>) body.getOrDefault("usage", Map.of());
        return new Completion(
                String.valueOf(body.getOrDefault("id", "")),
                text,
                ((Number) usage.getOrDefault("prompt_tokens", 0.0)).intValue(),
                ((Number) usage.getOrDefault("completion_tokens", 0.0)).intValue(),
                Boolean.TRUE.equals(body.get("cached")),
                String.valueOf(body.getOrDefault("backend", "")),
                String.valueOf(body.getOrDefault("finish_reason", "")));
    }
}
