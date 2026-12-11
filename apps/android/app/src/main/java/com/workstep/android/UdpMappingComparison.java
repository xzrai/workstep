package com.workstep.android;

import java.io.IOException;
import java.net.DatagramSocket;
import java.net.InetSocketAddress;
import java.nio.channels.DatagramChannel;
import java.net.StandardProtocolFamily;

/** Four IPv4 Binding measurements on the same socket, with a repeated baseline. */
final class UdpMappingComparison implements AutoCloseable {
    private DatagramSocket socket;
    private boolean closed;
    int localPort;
    String stage = "binding";

    // The primary and alternate endpoints advertised by the public STUNTMAN service.
    // Keep destinations fixed in the APK; a WebView message supplies no network address.
    String[] measure() throws Exception {
        return measure("3.22.142.132", "3.135.212.85", 3478, 3479);
    }

    String[] measure(String primary, String alternate, int port, int alternatePort) throws Exception {
        DatagramSocket bound;
        synchronized (this) {
            if (closed || socket != null) throw new IOException("Comparison closed or already running");
            socket = DatagramChannel.open(StandardProtocolFamily.INET).socket();
            // Android's DatagramSocket adaptor may use an incompatible wildcard for null.
            socket.bind(new InetSocketAddress("0.0.0.0", 0));
            bound = socket;
            localPort = bound.getLocalPort();
        }
        stage = "observing";
        String[] hosts = {primary, primary, alternate, primary};
        int[] ports = {port, alternatePort, port, port};
        String[] results = new String[hosts.length];
        for (int i = 0; i < hosts.length; i++) {
            try {
                InetSocketAddress mapped = TcpProbeSocket.observeUdp(bound, hosts[i], ports[i]);
                results[i] = mapped.getAddress().getHostAddress() + ":" + mapped.getPort();
            } catch (IOException error) {
                if (bound.isClosed()) throw error;
                results[i] = error.getClass().getSimpleName();
            }
        }
        return results;
    }

    @Override public synchronized void close() {
        closed = true;
        if (socket != null) socket.close();
    }
}
