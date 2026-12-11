package com.workstep.android;

/** A notification navigation and foreground refresh must not start two loads. */
enum WebViewResumeAction {
    NOTIFICATION, WAIT, RELOAD, RESUME;

    static WebViewResumeAction choose(boolean notification, boolean loading, boolean reload) {
        return choose(notification, loading, reload, false);
    }

    static WebViewResumeAction choose(boolean notification, boolean loading, boolean reload, boolean p2p) {
        if (notification) return NOTIFICATION;
        if (loading) return WAIT;
        if (p2p) return RESUME;
        return reload ? RELOAD : RESUME;
    }
}
