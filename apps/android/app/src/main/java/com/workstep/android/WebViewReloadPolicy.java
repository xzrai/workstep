package com.workstep.android;

/** Decides when "Reload" should try an in-page soft refresh to keep the active P2P tunnel alive. */
final class WebViewReloadPolicy {
    static final long SOFT_RELOAD_FALLBACK_MS = 1500L;

    static boolean shouldTrySoftReload(
            boolean hasActiveP2p,
            boolean hasWebView,
            boolean pageLoading,
            boolean pageHadError) {
        return hasActiveP2p && hasWebView && !pageLoading && !pageHadError;
    }

    private WebViewReloadPolicy() { }
}
