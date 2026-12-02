package com.workstep.android;

import org.junit.Test;
import static org.junit.Assert.*;

public class TcpTestPageTest {
    @Test public void bundledTestIsBoundToTheSelectedDevice() {
        String entry = "https://gateway.example/p2p/device/";
        assertTrue(TcpTestPage.matches(entry + "?native_tcp_test=1", entry));
        assertFalse(TcpTestPage.matches("https://evil.example/p2p/device/?native_tcp_test=1", entry));
        assertFalse(TcpTestPage.matches("https://gateway.example/p2p/other/?native_tcp_test=1", entry));
        assertFalse(TcpTestPage.matches(entry + "?direct_test=1", entry));
        assertFalse(TcpTestPage.matches(entry + "?native_tcp_test=1&extra=1", entry));
    }
}
