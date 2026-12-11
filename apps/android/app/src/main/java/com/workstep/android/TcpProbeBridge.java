package com.workstep.android;

import android.app.Activity;
import androidx.webkit.JavaScriptReplyProxy;
import org.json.JSONObject;
import java.net.URI;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/** Restricted to the saved P2P device's same-origin main frame by MainActivity. */
final class TcpProbeBridge {
    private final Activity activity;
    private final ScheduledExecutorService worker = Executors.newScheduledThreadPool(2);
    private TcpProbeSocket active;
    private UdpMultiProbe udpActive;
    private UdpMappingComparison comparison;
    private int generation;
    TcpProbeBridge(Activity activity) { this.activity = activity; }

    void handle(String raw, String origin, JavaScriptReplyProxy reply) {
        int id = -1;
        try {
            if (raw == null || raw.length() > 2048) throw new IllegalArgumentException();
            JSONObject message = new JSONObject(raw);
            id = message.getInt("id");
            String type = message.getString("type");
            if (type.equals("cancel")) { cancel(); return; }
            int requestId = id;
            if (comparison != null) throw new IllegalStateException();
            if (type.equals("udp_compare")) {
                if (active != null || udpActive != null) throw new IllegalStateException();
                UdpMappingComparison test = new UdpMappingComparison();
                comparison = test;
                worker.execute(() -> {
                    JSONObject result = new JSONObject();
                    try {
                        String[] measurements = test.measure();
                        result.put("type", type).put("udp_probe_version", 1)
                              .put("observations", new org.json.JSONArray(measurements))
                              .put("local_port", test.localPort);
                    } catch (Exception error) {
                        try { result.put("type","error").put("udp_probe_version",1)
                                .put("stage",test.stage).put("error_type",error.getClass().getSimpleName()); }
                        catch (org.json.JSONException ignored) {}
                    } finally { test.close(); }
                    activity.runOnUiThread(() -> {
                        if (comparison != test) return;
                        comparison = null;
                        try { reply.postMessage(result.put("id",requestId).toString()); }
                        catch (Exception ignored) {}
                    });
                });
                return;
            }
            if (type.equals("udp_prepare") || type.equals("udp_punch")) {
                UdpMultiProbe probe;
                if (type.equals("udp_prepare")) {
                    if (active != null || udpActive != null) throw new IllegalStateException();
                    probe = new UdpMultiProbe(message.getString("secret")); udpActive = probe;
                    int round = ++generation;
                    worker.schedule(() -> activity.runOnUiThread(() -> { if (generation == round) cancel(); }), 75, TimeUnit.SECONDS);
                } else {
                    probe = udpActive;
                    if (probe == null) throw new IllegalStateException();
                }
                String host = type.equals("udp_prepare") ? "stun.nextcloud.com" : message.getString("host");
                int port = type.equals("udp_prepare") ? 443 : message.getInt("port");
                worker.execute(() -> {
                    String error = "";
                    try {
                        if (type.equals("udp_prepare")) {
                            probe.prepare(java.net.InetSocketAddress.createUnresolved(host, port),
                                java.net.InetSocketAddress.createUnresolved("stun.cloudflare.com", 3478));
                        } else probe.punch(host,port);
                    }
                    catch (Exception cause) { error = cause.getClass().getSimpleName(); }
                    respondUdp(reply,requestId,probe,type,error);
                });
                return;
            }
            if (type.equals("prepare") || type.equals("mapping_check")) {
                if (active != null || udpActive != null) throw new IllegalStateException();
                boolean mappingCheck = type.equals("mapping_check");
                String host = mappingCheck ? "stun.nextcloud.com" : message.getString("host");
                int port = mappingCheck ? 443 : message.getInt("port");
                if (!TcpProbeSocket.allowedServer(host, port, URI.create(origin).getHost())) throw new IllegalArgumentException();
                TcpProbeSocket probe = new TcpProbeSocket(message.getString("secret"));
                active = probe; int round = ++generation;
                worker.schedule(() -> activity.runOnUiThread(() -> { if (generation == round) cancel(); }), 55, TimeUnit.SECONDS);
                worker.execute(() -> {
                    try {
                        if (mappingCheck) probe.checkMappings(); else probe.prepare(host, port);
                        respond(reply, requestId, probe, mappingCheck ? "mapping_result" : "prepared", probe.mappedHost, probe.mappedPort, 0, "");
                    } catch (Exception error) { respond(reply, requestId, probe, "error", "", 0, 0, error.getClass().getSimpleName()); }
                });
            } else if (type.equals("punch")) {
                TcpProbeSocket probe = active;
                if (probe == null) throw new IllegalStateException();
                String host = message.getString("host"); int port = message.getInt("port");
                worker.execute(() -> {
                    try { respond(reply, requestId, probe, "done", "", 0, probe.punch(host, port), ""); }
                    catch (Exception error) { respond(reply, requestId, probe, "error", "", 0, 0, error.getClass().getSimpleName()); }
                });
            } else throw new IllegalArgumentException();
        } catch (Exception error) {
            cancel();
            try { reply.postMessage(new JSONObject().put("id", id).put("type", "error").toString()); } catch (Exception ignored) {}
        }
    }
    private void respondUdp(JavaScriptReplyProxy reply, int id, UdpMultiProbe probe, String type, String error) {
        activity.runOnUiThread(() -> {
            if (udpActive != probe) return;
            try { reply.postMessage(new JSONObject().put("id",id).put("type",error.isEmpty() ? type : "error")
                    .put("udp_probe_version",1).put("host",probe.host).put("port",probe.port)
                    .put("candidatePorts", new org.json.JSONArray(probe.candidatePorts))
                    .put("stage",probe.stage).put("error_type",error).put("opened",probe.opened)
                    .put("sent",probe.sent).put("received",probe.received).put("validReceived",probe.validReceived)
                    .put("authenticated",probe.authenticated).put("peer",probe.peer).put("rtt_ms",probe.rtt).toString()); }
            catch (Exception ignored) {}
            if (!error.isEmpty() || type.equals("udp_punch")) cancel();
        });
    }
    private void respond(JavaScriptReplyProxy reply, int id, TcpProbeSocket probe, String type, String host, int port, long rtt, String errorType) {
        activity.runOnUiThread(() -> {
            if (active != probe) return;
            try { reply.postMessage(new JSONObject().put("id", id).put("type", type).put("host", host).put("port", port)
                    .put("rtt_ms", rtt).put("stage", probe.stage).put("error_type", errorType)
                    .put("attempts", probe.attempts).put("connected", probe.connected).put("authenticated", probe.authenticated)
                    .put("listenWindows", probe.listenWindows).put("inboundAccepted", probe.inboundAccepted)
                    .put("listen_error_type", probe.listenErrorType)
                    .put("last_error_type", probe.lastErrorType).put("error_counts", new JSONObject(probe.errorCounts))
                    .put("mapping_check_version", 1).put("local_port", probe.localPort)
                    .put("comparison_local_port", probe.comparisonLocalPort)
                    .put("comparison_host", probe.comparisonHost).put("comparison_port", probe.comparisonPort)
                    .put("tcp_mapping_status", probe.tcpMappingStatus())
                    .put("mapping_error", probe.mappingError).put("comparison_error", probe.comparisonError)
                    .put("udp_host", probe.udpHost).put("udp_port", probe.udpPort)
                    .put("udp_second_host", probe.udpSecondHost).put("udp_second_port", probe.udpSecondPort)
                    .put("udp_local_port", probe.udpLocalPort).put("udp_mapping_status", probe.udpMappingStatus())
                    .put("udp_error", probe.udpError).put("udp_second_error", probe.udpSecondError).toString()); }
            catch (Exception ignored) {}
            if (!type.equals("prepared") && !type.equals("mapping_result")) cancel();
        });
    }
    void cancel() { generation++; TcpProbeSocket probe = active; active = null; if (probe != null) probe.close();
        UdpMappingComparison test = comparison; comparison = null; if (test != null) test.close();
        UdpMultiProbe udp = udpActive; udpActive = null; if (udp != null) udp.close(); }
    void dispose() { cancel(); worker.shutdownNow(); }
}
