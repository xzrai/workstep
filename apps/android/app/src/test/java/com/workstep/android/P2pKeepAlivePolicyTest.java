package com.workstep.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import java.io.File;
import javax.xml.parsers.DocumentBuilderFactory;
import org.junit.Test;
import org.w3c.dom.Element;
import org.w3c.dom.NodeList;

public class P2pKeepAlivePolicyTest {
    @Test
    public void startsOnlyForHealthyActiveP2pSessionLeavingToBackground() {
        assertTrue(P2pKeepAlivePolicy.shouldStartOnPause(true, true, false, false, false));
        assertFalse(P2pKeepAlivePolicy.shouldStartOnPause(false, true, false, false, false));
        assertFalse(P2pKeepAlivePolicy.shouldStartOnPause(true, false, false, false, false));
        assertFalse(P2pKeepAlivePolicy.shouldStartOnPause(true, true, true, false, false));
        assertFalse(P2pKeepAlivePolicy.shouldStartOnPause(true, true, false, true, false));
        assertFalse(P2pKeepAlivePolicy.shouldStartOnPause(true, true, false, false, true));
    }

    @Test
    public void recognizesP2pWorkspacePageUrlsEvenWithoutSavedP2pShortcut() {
        assertTrue(P2pKeepAlivePolicy.isP2pPageUrl("https://gateway.workstep.me/p2p/dev-123/"));
        assertTrue(P2pKeepAlivePolicy.isP2pPageUrl("https://gateway.workstep.me/p2p/dev-123/tasks?tab=1"));
        assertTrue(P2pKeepAlivePolicy.isP2pPageUrl("http://192.168.1.10:8000/p2p/my_device"));
        assertFalse(P2pKeepAlivePolicy.isP2pPageUrl("https://gateway.workstep.me/workspace/dev-123/"));
        assertFalse(P2pKeepAlivePolicy.isP2pPageUrl("https://gateway.workstep.me/p2p/"));
        assertFalse(P2pKeepAlivePolicy.isP2pPageUrl("https://gateway.workstep.me/p2p-bootstrap/bootstrap.js"));
        assertFalse(P2pKeepAlivePolicy.isP2pPageUrl("about:blank"));
        assertFalse(P2pKeepAlivePolicy.isP2pPageUrl(null));
    }

    @Test
    public void clampsKeepAliveDurationToSafeShortTermWindow() {
        assertEquals(180_000L, P2pKeepAlivePolicy.DEFAULT_TIMEOUT_MS);
        assertEquals(180_000L, P2pKeepAlivePolicy.resolveTimeoutMs(0L));
        assertEquals(180_000L, P2pKeepAlivePolicy.resolveTimeoutMs(-5000L));
        assertEquals(10_000L, P2pKeepAlivePolicy.resolveTimeoutMs(1000L));
        assertEquals(120_000L, P2pKeepAlivePolicy.resolveTimeoutMs(120_000L));
        assertEquals(300_000L, P2pKeepAlivePolicy.resolveTimeoutMs(900_000L));
    }

    @Test
    public void rapidPauseResumeWaitsForStartCommandBeforeStopping() {
        P2pKeepAlivePolicy.Coordinator state = new P2pKeepAlivePolicy.Coordinator();
        state.onStartDispatched();
        // User resumes before Service.onCreate/onStartCommand runs: must NOT call stopService early.
        assertFalse(state.onStopRequested());
        // Service now enters foreground in onCreate + onStartCommand, then immediately self-stops.
        state.onForegroundStarted();
        assertTrue(state.onStartCommandHandled());
    }

    @Test
    public void normalLifecycleStopsImmediatelyOnResumeAfterStartCommand() {
        P2pKeepAlivePolicy.Coordinator state = new P2pKeepAlivePolicy.Coordinator();
        state.onStartDispatched();
        state.onForegroundStarted();
        assertFalse(state.onStartCommandHandled());
        // Service is already in foreground with no queued starts: resume stops it immediately.
        assertTrue(state.onStopRequested());
    }

    @Test
    public void queuedSecondStartPreventsPrematureStopUntilDrained() {
        P2pKeepAlivePolicy.Coordinator state = new P2pKeepAlivePolicy.Coordinator();
        state.onStartDispatched();
        assertFalse(state.onStopRequested());
        state.onStartDispatched();
        state.onForegroundStarted();
        // First onStartCommand drains 1 of 2; second is still desired, so do not stop.
        assertFalse(state.onStartCommandHandled());
        assertFalse(state.onStartCommandHandled());
        // Now user resumes -> stops immediately.
        assertTrue(state.onStopRequested());
    }

    @Test
    public void failedDispatchRollsBackPendingCount() {
        P2pKeepAlivePolicy.Coordinator state = new P2pKeepAlivePolicy.Coordinator();
        state.onStartDispatched();
        state.onStartDispatchFailed();
        assertFalse(state.isDesiredRunning());
        assertFalse(state.onStopRequested());
    }

    @Test
    public void wakeLockTimeoutAddsSafetyBufferOverClampedKeepAliveDuration() {
        assertEquals(185_000L, P2pKeepAlivePolicy.wakeLockTimeoutMs(0L));
        assertEquals(15_000L, P2pKeepAlivePolicy.wakeLockTimeoutMs(1000L));
        assertEquals(305_000L, P2pKeepAlivePolicy.wakeLockTimeoutMs(900_000L));
    }

    @Test
    public void manifestDeclaresWakeLockPermissionForKeepAliveService() throws Exception {
        DocumentBuilderFactory factory = DocumentBuilderFactory.newInstance();
        factory.setNamespaceAware(true);
        NodeList entries = factory.newDocumentBuilder()
                .parse(new File("src/main/AndroidManifest.xml"))
                .getElementsByTagName("uses-permission");
        String android = "http://schemas.android.com/apk/res/android";
        boolean found = false;
        for (int i = 0; i < entries.getLength(); i++) {
            Element entry = (Element) entries.item(i);
            if ("android.permission.WAKE_LOCK".equals(entry.getAttributeNS(android, "name"))) {
                found = true;
                assertFalse(entry.hasAttributeNS(android, "maxSdkVersion"));
            }
        }
        assertTrue("P2pKeepAliveService requires WAKE_LOCK permission", found);
    }
}
