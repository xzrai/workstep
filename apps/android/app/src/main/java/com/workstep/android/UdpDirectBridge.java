package com.workstep.android;

import android.app.Activity;
import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.util.Base64;
import androidx.webkit.JavaScriptReplyProxy;
import androidx.webkit.WebMessageCompat;
import androidx.webkit.WebViewFeature;
import org.json.JSONArray;
import org.json.JSONObject;
import java.net.InetSocketAddress;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * WebView bridge ("WorkStepUdpDirect") exposing UdpDirectTunnel as a DataChannel-like transport.
 * Wire frames to JS:
 *  - String starting with 'C': JSON control event (prepared / open / closed / error)
 *  - String starting with 'T': UTF-8 DataChannel text payload (zero double-encoding)
 *  - ArrayBuffer (byte[]) or String 'B'+base64: DataChannel binary payload
 */
final class UdpDirectBridge {
    private final Activity activity;
    private final ExecutorService worker = Executors.newCachedThreadPool();
    private volatile UdpDirectTunnel active;
    private volatile JavaScriptReplyProxy activeReply;

    UdpDirectBridge(Activity activity) {
        this.activity = activity;
    }

    void handle(WebMessageCompat message, JavaScriptReplyProxy reply) {
        try {
            if (message.getType() == WebMessageCompat.TYPE_ARRAY_BUFFER) {
                UdpDirectTunnel tunnel = active;
                if (tunnel != null) {
                    tunnel.sendBytes(message.getArrayBuffer());
                }
                return;
            }
            String raw = message.getData();
            if (raw == null || raw.isEmpty()) return;
            if (raw.charAt(0) == 'T') {
                UdpDirectTunnel tunnel = active;
                if (tunnel != null) tunnel.sendText(raw.substring(1));
                return;
            }
            if (raw.charAt(0) == 'B') {
                UdpDirectTunnel tunnel = active;
                if (tunnel != null) tunnel.sendBytes(Base64.decode(raw.substring(1), Base64.NO_WRAP));
                return;
            }
            JSONObject cmd = new JSONObject(raw);
            String type = cmd.optString("cmd", "");
            if ("network".equals(type)) {
                postControlRaw(reply, new JSONObject()
                        .put("event", "network")
                        .put("transport", currentNetworkTransport()));
                return;
            }
            if ("close".equals(type)) {
                cancel();
                return;
            }
            if ("prepare".equals(type)) {
                cancel();
                String secret = cmd.getString("secret");
                UdpDirectTunnel tunnel = new UdpDirectTunnel(secret);
                active = tunnel;
                activeReply = reply;
                worker.execute(() -> {
                    try {
                        tunnel.prepare(
                                InetSocketAddress.createUnresolved("stun.nextcloud.com", 443),
                                InetSocketAddress.createUnresolved("stun.cloudflare.com", 3478)
                        );
                        JSONObject ev = new JSONObject()
                                .put("event", "prepared")
                                .put("host", tunnel.host)
                                .put("port", tunnel.port)
                                .put("candidatePorts", new JSONArray(tunnel.candidatePorts));
                        postControl(tunnel, reply, ev);
                    } catch (Exception error) {
                        postError(tunnel, reply, "udp_mapping_failed", error);
                    }
                });
                return;
            }
            if ("connect".equals(type)) {
                UdpDirectTunnel tunnel = active;
                if (tunnel == null) {
                    postControlRaw(reply, new JSONObject().put("event", "error").put("code", "not_prepared"));
                    return;
                }
                String host = cmd.getString("host");
                int port = cmd.getInt("port");
                activeReply = reply;
                worker.execute(() -> {
                    try {
                        tunnel.connectAndRun(host, port, new UdpDirectTunnel.Listener() {
                            @Override
                            public void onOpen(String peer, long rttMs) {
                                try {
                                    JSONObject ev = new JSONObject()
                                            .put("event", "open")
                                            .put("peer", peer)
                                            .put("localEndpoint", tunnel.host + ":" + tunnel.port)
                                            .put("rttMs", rttMs);
                                    postControl(tunnel, reply, ev);
                                } catch (Exception ignored) {}
                            }

                            @Override
                            public void onText(String text) {
                                postText(tunnel, reply, text);
                            }

                            @Override
                            public void onBytes(byte[] data) {
                                postBinary(tunnel, reply, data);
                            }

                            @Override
                            public void onClosed(String reason) {
                                try {
                                    postControl(tunnel, reply, new JSONObject().put("event", "closed").put("reason", reason));
                                } catch (Exception ignored) {}
                                if (active == tunnel) cancel();
                            }
                        });
                    } catch (Exception error) {
                        postError(tunnel, reply, "udp_direct_failed", error);
                    }
                });
            }
        } catch (Exception error) {
            try {
                postControlRaw(reply, new JSONObject().put("event", "error").put("code", error.getClass().getSimpleName()));
            } catch (Exception ignored) {}
        }
    }

    private String currentNetworkTransport() {
        try {
            ConnectivityManager cm = (ConnectivityManager) activity.getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return "unknown";
            Network network = cm.getActiveNetwork();
            if (network == null) return "none";
            NetworkCapabilities caps = cm.getNetworkCapabilities(network);
            if (caps == null) return "unknown";
            if (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return "wifi";
            if (caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) return "ethernet";
            if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) return "cellular";
            return "other";
        } catch (RuntimeException ignored) {
            return "unknown";
        }
    }

    private void postControl(UdpDirectTunnel tunnel, JavaScriptReplyProxy reply, JSONObject json) {
        activity.runOnUiThread(() -> {
            if (active != tunnel) return;
            postControlRaw(reply, json);
        });
    }

    private void postControlRaw(JavaScriptReplyProxy reply, JSONObject json) {
        try { reply.postMessage("C" + json.toString()); } catch (Exception ignored) {}
    }

    private void postText(UdpDirectTunnel tunnel, JavaScriptReplyProxy reply, String text) {
        activity.runOnUiThread(() -> {
            if (active != tunnel) return;
            try { reply.postMessage("T" + text); } catch (Exception ignored) {}
        });
    }

    private void postBinary(UdpDirectTunnel tunnel, JavaScriptReplyProxy reply, byte[] data) {
        activity.runOnUiThread(() -> {
            if (active != tunnel) return;
            try {
                if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_ARRAY_BUFFER)) {
                    reply.postMessage(data);
                } else {
                    reply.postMessage("B" + Base64.encodeToString(data, Base64.NO_WRAP));
                }
            } catch (Exception ignored) {}
        });
    }

    private void postError(UdpDirectTunnel tunnel, JavaScriptReplyProxy reply, String code, Exception error) {
        activity.runOnUiThread(() -> {
            if (active != tunnel) return;
            try {
                reply.postMessage("C" + new JSONObject()
                        .put("event", "error")
                        .put("code", code)
                        .put("detail", error.getClass().getSimpleName()).toString());
            } catch (Exception ignored) {}
            cancel();
        });
    }

    void cancel() {
        UdpDirectTunnel tunnel = active;
        active = null;
        activeReply = null;
        if (tunnel != null) tunnel.close();
    }

    void dispose() {
        cancel();
        worker.shutdownNow();
    }
}
