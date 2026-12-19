package gatewayclient;

/** Any failure reported by the gateway. */
public class GatewayException extends RuntimeException {
    private static final long serialVersionUID = 1L;
    public final int status;

    public GatewayException(int status, String message) {
        super(message);
        this.status = status;
    }

    /** HTTP 429: which allowance ran out, and how long to wait. */
    public static final class RateLimited extends GatewayException {
        private static final long serialVersionUID = 1L;
        public final String limit;
        public final double retryAfterSeconds;

        public RateLimited(String message, String limit, double retryAfterSeconds) {
            super(429, message);
            this.limit = limit;
            this.retryAfterSeconds = retryAfterSeconds;
        }
    }

    /** A stream that failed after some text had arrived. */
    public static final class StreamInterrupted extends GatewayException {
        private static final long serialVersionUID = 1L;
        public final String partial;

        public StreamInterrupted(String message, String partial) {
            super(502, message);
            this.partial = partial;
        }
    }
}
