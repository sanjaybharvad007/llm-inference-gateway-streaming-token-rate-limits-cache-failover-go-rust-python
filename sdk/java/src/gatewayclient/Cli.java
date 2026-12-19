package gatewayclient;

import java.util.ArrayList;
import java.util.List;
import java.util.stream.Collectors;

/**
 * java -cp build/java gatewayclient.Cli BASE_URL API_KEY PROMPT [MAX_TOKENS]
 * Streams a completion and prints one JSON line: the pieces as they arrived and the final usage.
 */
public final class Cli {
    public static void main(String[] args) {
        if (args.length < 3) {
            System.err.println("usage: Cli BASE_URL API_KEY PROMPT [MAX_TOKENS]");
            System.exit(2);
        }
        List<String> pieces = new ArrayList<>();
        try {
            Completion c = new GatewayClient(args[0], args[1]).stream(args[2], args.length > 3 ? Integer.parseInt(args[3]) : 16, 0.0, pieces::add);
            String list = pieces.stream().map(Json::quote).collect(Collectors.joining(","));
            System.out.println("{\"pieces\":[" + list + "],\"usage\":{\"prompt_tokens\":" + c.promptTokens() + ",\"completion_tokens\":" + c.completionTokens()
                    + ",\"total_tokens\":" + c.totalTokens() + "},\"cached\":" + c.cached() + "}");
        } catch (GatewayException e) {
            System.err.println(e.getClass().getSimpleName() + ": " + e.getMessage());
            System.exit(1);
        }
    }
}
