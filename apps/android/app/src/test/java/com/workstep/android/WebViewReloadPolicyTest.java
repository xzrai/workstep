package com.workstep.android;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import org.junit.Test;

public class WebViewReloadPolicyTest {
    @Test
    public void softReloadsOnlyWhenHealthyP2pPageIsLoaded() {
        assertTrue(WebViewReloadPolicy.shouldTrySoftReload(true, true, false, false));
        assertFalse(WebViewReloadPolicy.shouldTrySoftReload(false, true, false, false));
        assertFalse(WebViewReloadPolicy.shouldTrySoftReload(true, false, false, false));
        assertFalse(WebViewReloadPolicy.shouldTrySoftReload(true, true, true, false));
        assertFalse(WebViewReloadPolicy.shouldTrySoftReload(true, true, false, true));
    }
}
