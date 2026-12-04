package com.workstep.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.Instrumentation;
import android.content.Intent;
import android.os.Bundle;
import android.widget.TextView;

/** Renders the receipt shown after saving a downloaded APK. */
public final class DownloadReceiptTest extends Instrumentation {
    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        try {
            Activity activity = startActivitySync(new Intent(getTargetContext(), MainActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            runOnMainSync(() -> {
                AlertDialog receipt = DownloadReceipt.show(activity, null);
                TextView message = receipt.findViewById(android.R.id.message);
                if (!receipt.isShowing() || !message.getText().equals(activity.getString(R.string.saved_to_downloads))
                        || !receipt.getButton(AlertDialog.BUTTON_POSITIVE).isShown()) {
                    throw new AssertionError("Missing download location or action");
                }
            });
            waitForIdleSync();
            getUiAutomation().waitForIdle(500, 5000);
            try (java.io.OutputStream image = getTargetContext().openFileOutput("download-receipt.png", 0)) {
                getUiAutomation().takeScreenshot().compress(android.graphics.Bitmap.CompressFormat.PNG, 100, image);
            }
            finish(Activity.RESULT_OK, result);
        } catch (Throwable error) {
            result.putString("error", error.toString());
            finish(Activity.RESULT_CANCELED, result);
        }
    }
}
