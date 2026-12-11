package com.workstep.android;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class ApkDownloadPolicyTest {
    @Test
    public void onlyOwnPackageOffersInstallationAfterSaving() {
        assertTrue(ApkDownloadPolicy.shouldOfferInstall("com.workstep.android", "com.workstep.android"));
        assertFalse(ApkDownloadPolicy.shouldOfferInstall("com.workstep.android", "com.workstep.mobile"));
        assertFalse(ApkDownloadPolicy.shouldOfferInstall("com.workstep.android", null));
    }

    @Test
    public void interceptsApksAndLeavesOtherDownloadsAlone() {
        assertTrue(ApkDownloadPolicy.isApk("app-debug.apk", "application/octet-stream"));
        assertTrue(ApkDownloadPolicy.isApk("WorkStep.APK", null));
        assertTrue(ApkDownloadPolicy.isApk("download", "application/vnd.android.package-archive"));
        assertFalse(ApkDownloadPolicy.isApk("report.pdf", "application/pdf"));
        assertFalse(ApkDownloadPolicy.isApk("notes.txt", "text/plain"));
    }
}
