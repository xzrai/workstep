package com.workstep.android;

import java.net.URI;

/** Only the selected, saved P2P device may open the bundled TCP test page. */
final class TcpTestPage {
    static String url(P2pConnection device) { return device.entryUrl() + "?native_tcp_test=1#pair_key=" + device.key(); }

    static boolean matches(String value, String entry) {
        try {
            URI url = URI.create(value), base = URI.create(entry);
            return url.getUserInfo() == null && base.getScheme().equals(url.getScheme())
                    && base.getRawAuthority().equals(url.getRawAuthority())
                    && base.getRawPath().equals(url.getRawPath())
                    && "native_tcp_test=1".equals(url.getRawQuery());
        } catch (Exception error) { return false; }
    }
}
