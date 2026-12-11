package com.workstep.android;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.graphics.drawable.Icon;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;

/**
 * Lightweight main-process foreground service that keeps the active WebView + native UDP P2P
 * tunnel unfrozen during brief app switches, then stops automatically after a short timeout.
 */
public final class P2pKeepAliveService extends Service {
    static final String ACTION_START = "com.workstep.android.START_P2P_KEEPALIVE";
    static final String EXTRA_TIMEOUT_MS = "timeout_ms";
    private static final String CHANNEL_ID = "workstep_p2p_keepalive";
    private static final int NOTIFICATION_ID = 7002;

    private static final P2pKeepAlivePolicy.Coordinator coordinator = new P2pKeepAlivePolicy.Coordinator();
    private static P2pKeepAliveService activeInstance;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable autoStop = () -> {
        if (coordinator.onStopRequested()) {
            releaseWakeLock();
            CrashReports.log(P2pKeepAliveService.this, "网页主进程", "短时后台保活到期自动停止", null);
            stopSelf();
        }
    };
    private boolean foregroundReady;
    private PowerManager.WakeLock wakeLock;

    static void requestStart(Context context, long timeoutMs) {
        Intent intent = new Intent(context, P2pKeepAliveService.class);
        intent.setAction(ACTION_START);
        intent.putExtra(EXTRA_TIMEOUT_MS, P2pKeepAlivePolicy.resolveTimeoutMs(timeoutMs));
        coordinator.onStartDispatched();
        try {
            context.startForegroundService(intent);
        } catch (RuntimeException error) {
            coordinator.onStartDispatchFailed();
            android.util.Log.e("WorkStep", "Cannot start P2P keepalive", error);
            CrashReports.log(context, "网页主进程", "启动短时后台保活失败", error);
        }
    }

    static void requestStop() {
        boolean canStopNow = coordinator.onStopRequested();
        if (canStopNow && activeInstance != null) {
            activeInstance.stopNow();
        }
    }

    private void stopNow() {
        handler.removeCallbacks(autoStop);
        releaseWakeLock();
        stopSelf();
    }

    private void acquireWakeLock(long timeoutMs) {
        try {
            if (wakeLock == null) {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                if (pm == null) return;
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "WorkStep:P2pKeepAlive");
                wakeLock.setReferenceCounted(false);
            }
            wakeLock.acquire(P2pKeepAlivePolicy.wakeLockTimeoutMs(timeoutMs));
        } catch (RuntimeException error) {
            android.util.Log.w("WorkStep", "Cannot acquire P2P keepalive wake lock", error);
        }
    }

    private void releaseWakeLock() {
        PowerManager.WakeLock lock = wakeLock;
        if (lock == null) return;
        try {
            if (lock.isHeld()) lock.release();
        } catch (RuntimeException ignored) {
        }
    }

    private boolean ensureForeground() {
        try {
            Notification notice = buildNotification(this);
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(NOTIFICATION_ID, notice, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            } else {
                startForeground(NOTIFICATION_ID, notice);
            }
            foregroundReady = true;
            coordinator.onForegroundStarted();
            return true;
        } catch (RuntimeException error) {
            android.util.Log.e("WorkStep", "Cannot promote P2P keepalive to foreground", error);
            CrashReports.log(this, "网页主进程", "短时后台保活进入前台失败", error);
            return false;
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        activeInstance = this;
        if (!ensureForeground()) {
            stopSelf();
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        activeInstance = this;
        // Android requires startForeground() for every startForegroundService() delivery.
        if (!ensureForeground()) {
            handler.removeCallbacks(autoStop);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (intent == null) {
            coordinator.onStartCommandHandled();
            handler.removeCallbacks(autoStop);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (coordinator.onStartCommandHandled()) {
            handler.removeCallbacks(autoStop);
            stopSelf();
            return START_NOT_STICKY;
        }
        long timeoutMs = P2pKeepAlivePolicy.resolveTimeoutMs(
                intent.getLongExtra(EXTRA_TIMEOUT_MS, P2pKeepAlivePolicy.DEFAULT_TIMEOUT_MS));
        acquireWakeLock(timeoutMs);
        handler.removeCallbacks(autoStop);
        handler.postDelayed(autoStop, timeoutMs);
        CrashReports.log(this, "网页主进程", "短时后台保活已启动；时长=" + (timeoutMs / 1000L) + "秒", null);
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        handler.removeCallbacks(autoStop);
        releaseWakeLock();
        if (activeInstance == this) {
            activeInstance = null;
        }
        coordinator.onServiceDestroyed();
        if (foregroundReady) {
            foregroundReady = false;
            stopForeground(STOP_FOREGROUND_REMOVE);
            CrashReports.log(this, "网页主进程", "短时后台保活已停止", null);
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private static Notification buildNotification(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager != null) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    context.getString(R.string.p2p_keepalive_channel),
                    NotificationManager.IMPORTANCE_LOW);
            channel.setSound(null, null);
            channel.enableVibration(false);
            channel.setShowBadge(false);
            manager.createNotificationChannel(channel);
        }
        Intent open = new Intent(context, MainActivity.class);
        open.setAction(Intent.ACTION_MAIN);
        open.addCategory(Intent.CATEGORY_LAUNCHER);
        open.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pending = PendingIntent.getActivity(
                context,
                NOTIFICATION_ID,
                open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(context, CHANNEL_ID)
                .setSmallIcon(R.drawable.notification_icon)
                .setLargeIcon(Icon.createWithResource(context, R.drawable.app_icon))
                .setContentTitle(context.getString(R.string.p2p_keepalive_title))
                .setContentText(context.getString(R.string.p2p_keepalive_body))
                .setContentIntent(pending)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .build();
    }
}
