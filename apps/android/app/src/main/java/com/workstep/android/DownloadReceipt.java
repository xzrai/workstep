package com.workstep.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.net.Uri;
import android.widget.Toast;

/** Opens the selected document, or the system Downloads list for automatically saved APKs. */
final class DownloadReceipt {
    static AlertDialog show(Activity activity, Uri document) {
        boolean inDownloads = document == null;
        return new AlertDialog.Builder(activity)
                .setTitle(R.string.download_complete)
                .setMessage(inDownloads ? R.string.saved_to_downloads : R.string.saved_to_selected_location)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(inDownloads ? R.string.view_downloads : R.string.open_saved_file, (dialog, which) -> {
                    Intent open = inDownloads ? new Intent(DownloadManager.ACTION_VIEW_DOWNLOADS)
                            : new Intent(Intent.ACTION_VIEW, document).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    try {
                        activity.startActivity(open);
                    } catch (ActivityNotFoundException | SecurityException error) {
                        Toast.makeText(activity, R.string.cannot_open_download, Toast.LENGTH_LONG).show();
                    }
                }).show();
    }

    private DownloadReceipt() {}
}
