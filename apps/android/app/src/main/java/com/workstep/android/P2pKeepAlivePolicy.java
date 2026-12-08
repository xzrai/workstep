package com.workstep.android;

/** Pure policy and lifecycle coordinator for the short-term main-process P2P keepalive service. */
final class P2pKeepAlivePolicy {
    static final long DEFAULT_TIMEOUT_MS = 180_000L;
    static final long MIN_TIMEOUT_MS = 10_000L;
    static final long MAX_TIMEOUT_MS = 300_000L;
    static final long WAKE_LOCK_BUFFER_MS = 5_000L;

    static boolean shouldStartOnPause(
            boolean hasActiveP2p,
            boolean hasWebView,
            boolean isFinishing,
            boolean isChangingConfigurations,
            boolean pageHadError) {
        return hasActiveP2p
                && hasWebView
                && !isFinishing
                && !isChangingConfigurations
                && !pageHadError;
    }

    static boolean isP2pPageUrl(String rawUrl) {
        if (rawUrl == null || rawUrl.isEmpty()) return false;
        try {
            java.net.URI uri = java.net.URI.create(rawUrl);
            String scheme = uri.getScheme();
            if (!"http".equalsIgnoreCase(scheme) && !"https".equalsIgnoreCase(scheme)) return false;
            String path = uri.getPath();
            if (path == null || !path.startsWith("/p2p/")) return false;
            int end = path.indexOf('/', 5);
            String deviceSegment = end < 0 ? path.substring(5) : path.substring(5, end);
            return !deviceSegment.isEmpty();
        } catch (IllegalArgumentException error) {
            return false;
        }
    }

    static long resolveTimeoutMs(long requestedMs) {
        if (requestedMs <= 0L) return DEFAULT_TIMEOUT_MS;
        return Math.max(MIN_TIMEOUT_MS, Math.min(MAX_TIMEOUT_MS, requestedMs));
    }

    static long wakeLockTimeoutMs(long requestedMs) {
        return resolveTimeoutMs(requestedMs) + WAKE_LOCK_BUFFER_MS;
    }

    /**
     * Tracks main-thread startForegroundService() dispatches so rapid pause/resume cycles never
     * stop the service before Android delivers onStartCommand() and startForeground().
     */
    static final class Coordinator {
        private boolean desiredRunning;
        private boolean foregroundStarted;
        private int pendingStarts;

        void onStartDispatched() {
            desiredRunning = true;
            pendingStarts += 1;
        }

        void onStartDispatchFailed() {
            if (pendingStarts > 0) pendingStarts -= 1;
            if (pendingStarts == 0) desiredRunning = false;
        }

        void onForegroundStarted() {
            foregroundStarted = true;
        }

        /** Called after onStartCommand() has ensured startForeground(). Returns true if the service should stop now. */
        boolean onStartCommandHandled() {
            if (pendingStarts > 0) pendingStarts -= 1;
            return !desiredRunning && pendingStarts == 0;
        }

        /** Called on Activity resume/destroy. Returns true only when it is safe to stopSelf() immediately. */
        boolean onStopRequested() {
            desiredRunning = false;
            return foregroundStarted && pendingStarts == 0;
        }

        void onServiceDestroyed() {
            foregroundStarted = false;
            pendingStarts = 0;
        }

        boolean isDesiredRunning() {
            return desiredRunning;
        }
    }

    private P2pKeepAlivePolicy() { }
}
