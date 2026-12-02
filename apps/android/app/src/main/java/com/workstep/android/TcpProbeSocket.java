package com.workstep.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.ServerSocket;
import java.net.SocketTimeoutException;
import java.net.DatagramSocket;
import java.net.DatagramPacket;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** Source-port-preserving TCP punch. Only fixed, authenticated diagnostic frames. */
final class TcpProbeSocket implements AutoCloseable {
    private final Set<Socket> sockets = Collections.synchronizedSet(new HashSet<>());
    private final byte[] key;
    private volatile boolean closed;
    private InetSocketAddress local;
    private boolean localNetwork;
    volatile String stage = "prepare";
    String mappedHost;
    int mappedPort;
    int attempts;
    int connected;
    int listenWindows;
    int inboundAccepted;
    String listenErrorType = "";
    private volatile ServerSocket listener;
    boolean authenticated;
    String lastErrorType = "";
    int localPort;
    int comparisonLocalPort;
    String comparisonHost = "";
    int comparisonPort;
    String mappingError = "";
    String comparisonError = "";
    String udpHost = "";
    int udpPort;
    String udpSecondHost = "";
    int udpSecondPort;
    int udpLocalPort;
    String udpError = "";
    String udpSecondError = "";
    private volatile DatagramSocket udp;
    final java.util.Map<String,Integer> errorCounts = new java.util.TreeMap<>();

    static boolean allowedServer(String host, int port, String originHost) {
        return ("stun.nextcloud.com".equals(host) && port == 443) || originHost.equals(host);
    }

    static final class MappingIPv4RequiredException extends IOException {
        MappingIPv4RequiredException() { super("TCP IPv4 mapping required"); }
    }

    static InetSocketAddress parseMapping(byte[] header, byte[] body, byte[] nonce) throws IOException {
        if (header.length != 20) throw new IOException("Invalid TCP STUN header");
        ByteBuffer reply = ByteBuffer.wrap(header);
        if (reply.getShort() != 0x101 || (reply.getShort() & 0xffff) != body.length || reply.getInt() != 0x2112A442)
            throw new IOException("Invalid TCP STUN response");
        byte[] responseNonce = new byte[12]; reply.get(responseNonce);
        if (!MessageDigest.isEqual(nonce, responseNonce)) throw new IOException("Invalid TCP STUN transaction");
        ByteBuffer attributes = ByteBuffer.wrap(body);
        InetSocketAddress mapped = null;
        while (attributes.remaining() >= 4) {
            int kind = attributes.getShort() & 0xffff, length = attributes.getShort() & 0xffff;
            int next = attributes.position() + ((length + 3) / 4) * 4;
            if (next > body.length) throw new IOException("Truncated TCP STUN attribute");
            if (kind == 0x20) {
                if (length < 4 || attributes.get() != 0) throw new IOException("Invalid TCP mapping");
                if (attributes.get() != 1) throw new MappingIPv4RequiredException();
                if (length != 8) throw new IOException("Invalid TCP IPv4 mapping");
                int port = (attributes.getShort() & 0xffff) ^ 0x2112;
                if (port == 0) throw new IOException("Invalid mapped port");
                byte[] address = ByteBuffer.allocate(4).putInt(attributes.getInt() ^ 0x2112A442).array();
                mapped = new InetSocketAddress(InetAddress.getByAddress(address), port);
            }
            attributes.position(next);
        }
        if (attributes.hasRemaining() || mapped == null) throw new IOException("Missing TCP mapped address");
        return mapped;
    }

    TcpProbeSocket(String secret) {
        if (!secret.matches("[0-9a-f]{64}")) throw new IllegalArgumentException("Invalid probe key");
        key = new byte[32];
        for (int i = 0; i < 32; i++) key[i] = (byte) Integer.parseInt(secret.substring(i * 2, i * 2 + 2), 16);
    }

    private Socket socket() throws IOException {
        if (closed) throw new IOException("Cancelled");
        Socket socket = new Socket();
        socket.setReuseAddress(true);
        socket.setTcpNoDelay(true);
        socket.setSoTimeout(1500);
        sockets.add(socket);
        if (closed) { socket.close(); throw new IOException("Cancelled"); }
        return socket;
    }

    void prepare(String host, int port) throws Exception {
        if (port < 1 || port > 65535) throw new IOException("Invalid TCP STUN port");
        stage = "resolving";
        InetAddress server = null;
        for (InetAddress address : InetAddress.getAllByName(host)) if (address.getAddress().length == 4) { server = address; break; }
        if (server == null) throw new IOException("TCP IPv4 mapping unavailable");
        localNetwork = server.isLoopbackAddress() || server.isSiteLocalAddress();
        Socket mapping = socket();
        mapping.bind(new InetSocketAddress(0));
        stage = "connecting";
        mapping.connect(new InetSocketAddress(server, port), 3500);
        local = (InetSocketAddress) mapping.getLocalSocketAddress();
        localPort = local.getPort();
        InetSocketAddress mapped = requestMapping(mapping);
        mappedPort = mapped.getPort();
        mappedHost = mapped.getAddress().getHostAddress();
        // Keep this established socket open while the peer is coordinated.
    }

    private InetSocketAddress requestMapping(Socket mapping) throws IOException {
        byte[] nonce = new byte[12]; new SecureRandom().nextBytes(nonce);
        ByteBuffer request = ByteBuffer.allocate(20).putShort((short) 1).putShort((short) 0).putInt(0x2112A442).put(nonce);
        stage = "stun_request";
        mapping.getOutputStream().write(request.array());
        stage = "stun_response";
        byte[] header = readExactly(mapping.getInputStream(), 20);
        int size = ByteBuffer.wrap(header).getShort(2) & 0xffff;
        if (size > 4096) throw new IOException("TCP STUN response too large");
        return parseMapping(header, readExactly(mapping.getInputStream(), size), nonce);
    }

    void compareMapping(String host, int port) throws Exception {
        if (local == null) throw new IOException("Primary mapping unavailable");
        Socket second = socket();
        second.bind(local);
        comparisonLocalPort = second.getLocalPort();
        if (comparisonLocalPort != localPort) throw new IOException("Source port changed");
        second.connect(new InetSocketAddress(ipv4(host),port),1500);
        InetSocketAddress mapped = requestMapping(second);
        comparisonHost = mapped.getAddress().getHostAddress(); comparisonPort = mapped.getPort();
    }

    private static InetAddress ipv4(String host) throws IOException {
        for (InetAddress address : InetAddress.getAllByName(host)) if (address.getAddress().length == 4) return address;
        throw new IOException("IPv4 address unavailable");
    }

    String tcpMappingStatus() { return mappingStatus(mappedHost,mappedPort,comparisonHost,comparisonPort); }
    String udpMappingStatus() { return mappingStatus(udpHost,udpPort,udpSecondHost,udpSecondPort); }
    private static String mappingStatus(String first, int firstPort, String second, int secondPort) {
        if (first == null || first.isEmpty() || second == null || second.isEmpty() || firstPort == 0 || secondPort == 0) return "unavailable";
        return first.equals(second) && firstPort == secondPort ? "same" : "changed";
    }

    void checkMappings() throws Exception {
        try { prepare("stun.nextcloud.com",443); }
        catch (Exception error) { mappingError = error.getClass().getSimpleName(); }
        if (closed) throw new IOException("Cancelled");
        if (mappedPort > 0) {
            try { compareMapping("turn.cloudflare.com",3478); }
            catch (Exception error) { comparisonError = error.getClass().getSimpleName(); }
        }
        if (closed) throw new IOException("Cancelled");
        DatagramSocket datagram = new DatagramSocket(null); udp = datagram;
        try {
            datagram.bind(new InetSocketAddress(0)); udpLocalPort = datagram.getLocalPort();
            if (closed) throw new IOException("Cancelled");
            try {
                InetSocketAddress first = observeUdp(datagram,"stun.nextcloud.com",443);
                udpHost = first.getAddress().getHostAddress(); udpPort = first.getPort();
            } catch (Exception error) { udpError = error.getClass().getSimpleName(); }
            if (closed) throw new IOException("Cancelled");
            try {
                InetSocketAddress second = observeUdp(datagram,"stun.cloudflare.com",3478);
                udpSecondHost = second.getAddress().getHostAddress(); udpSecondPort = second.getPort();
            } catch (Exception error) { udpSecondError = error.getClass().getSimpleName(); }
        } finally { datagram.close(); }
        stage = "mapping_complete";
    }

    static InetSocketAddress observeUdp(DatagramSocket datagram, String host, int port) throws Exception {
        InetAddress address = ipv4(host);
        byte[] nonce = new byte[12]; new SecureRandom().nextBytes(nonce);
        byte[] request = ByteBuffer.allocate(20).putShort((short)1).putShort((short)0).putInt(0x2112A442).put(nonce).array();
        for (int waitMs : new int[]{500,1000,1500}) {
            datagram.send(new DatagramPacket(request,request.length,address,port));
            long until = System.nanoTime() + waitMs * 1_000_000L;
            while (System.nanoTime() < until) {
                datagram.setSoTimeout((int)Math.max(1,(until-System.nanoTime())/1_000_000));
                DatagramPacket response = new DatagramPacket(new byte[4116],4116);
                try { datagram.receive(response); }
                catch (java.net.SocketTimeoutException timeout) { break; }
                if (!response.getAddress().equals(address) || response.getPort() != port || response.getLength() < 20) continue;
                byte[] packet = response.getData();
                if (!MessageDigest.isEqual(nonce,java.util.Arrays.copyOfRange(packet,8,20))) continue;
                return parseMapping(java.util.Arrays.copyOfRange(packet,0,20),
                        java.util.Arrays.copyOfRange(packet,20,response.getLength()),nonce);
            }
        }
        throw new java.net.SocketTimeoutException("UDP mapping response timed out");
    }

    long punch(String host, int port) throws Exception {
        if (!host.matches("[0-9.]{7,15}") || port < 1 || port > 65535 || local == null) throw new IOException("Invalid peer endpoint");
        InetAddress peer = InetAddress.getByName(host);
        if (peer.getAddress().length != 4 || peer.isAnyLocalAddress() || peer.isMulticastAddress()
                || (!localNetwork && (peer.isLoopbackAddress() || peer.isSiteLocalAddress() || peer.isLinkLocalAddress()))) throw new IOException("Invalid peer endpoint");
        InetSocketAddress target = new InetSocketAddress(peer, port);
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(15);
        long pause = 150;
        while (!closed && System.nanoTime() < deadline) {
            Socket outgoing = socket();
            try (outgoing) {
                attempts++;
                stage = "binding";
                outgoing.bind(local);
                stage = "connecting_peer";
                // Leave a pending simultaneous open to the kernel until the session deadline.
                outgoing.connect(target, remainingMillis(deadline));
                return verifyConnection(outgoing);
            } catch (IOException error) {
                recordPeerError(error);
            } finally {
                sockets.remove(outgoing);
            }

            long retryAt = Math.min(deadline, System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(pause));
            if (System.nanoTime() < retryAt) {
                try (Socket incoming = acceptDuringBackoff(target, retryAt)) {
                    if (incoming != null) {
                        sockets.add(incoming);
                        try {
                            if (closed) throw new IOException("Cancelled");
                            inboundAccepted++;
                            return verifyConnection(incoming);
                        } finally {
                            sockets.remove(incoming);
                        }
                    }
                } catch (IOException error) {
                    recordPeerError(error);
                }
                TimeUnit.NANOSECONDS.sleep(Math.max(0, retryAt - System.nanoTime()));
            }
            pause = Math.min(2000, pause * 3 / 2);
        }
        throw new IOException(closed ? "Cancelled" : "TCP punch timed out");
    }

    private static int remainingMillis(long until) {
        return (int)Math.max(1, TimeUnit.NANOSECONDS.toMillis(until - System.nanoTime()));
    }

    private void recordPeerError(IOException error) throws IOException {
        if (closed) throw error;
        lastErrorType = error.getClass().getSimpleName();
        errorCounts.merge(lastErrorType, 1, Integer::sum);
    }

    private Socket acceptDuringBackoff(InetSocketAddress target, long until) throws IOException {
        try (ServerSocket server = new ServerSocket()) {
            listener = server;
            if (closed) throw new IOException("Cancelled");
            try {
                server.setReuseAddress(true);
                server.bind(local, 4);
            } catch (IOException error) {
                if (closed) throw error;
                listenErrorType = error.getClass().getSimpleName();
                return null;
            }
            listenWindows++;
            stage = "listening_peer";
            while (!closed && System.nanoTime() < until) {
                server.setSoTimeout(remainingMillis(until));
                Socket candidate = server.accept();
                // The peer's NAT may select a different source port for this destination.
                // verifyConnection authenticates the candidate before the probe succeeds.
                if (target.getAddress().equals(candidate.getInetAddress())) return candidate;
                candidate.close();
            }
        } catch (SocketTimeoutException elapsed) {
            // The next active attempt uses the same local port.
        } finally {
            listener = null;
        }
        return null;
    }

    private long verifyConnection(Socket peerSocket) throws Exception {
        peerSocket.setSoTimeout(1500);
        connected++;
        stage = "peer_verification";
        byte[] random = new byte[16]; new SecureRandom().nextBytes(random);
        String nonce = hex(random);
        send(peerSocket, "{\"nonce\":\"" + nonce + "\",\"proof\":\"" + proof("client:" + nonce) + "\"}");
        String response = line(peerSocket.getInputStream());
        String challenge = field(response, "nonce", 32);
        if (!equal(field(response, "proof", 64), proof("server:" + nonce + ":" + challenge))) throw new IOException("Invalid peer proof");
        send(peerSocket, "{\"proof\":\"" + proof("finish:" + challenge) + "\"}");
        if (!line(peerSocket.getInputStream()).matches("\\{\\s*\"ready\"\\s*:\\s*true\\s*\\}")) throw new IOException("Invalid peer confirmation");
        stage = "ping";
        long started = System.nanoTime();
        send(peerSocket, "workstep-tcp-ping");
        if (!line(peerSocket.getInputStream()).equals("workstep-tcp-pong")) throw new IOException("Invalid probe reply");
        authenticated = true;
        stage = "complete";
        return (System.nanoTime() - started) / 1_000_000;
    }

    private static String field(String json, String name, int length) throws IOException {
        Matcher match = Pattern.compile("\"" + name + "\"\\s*:\\s*\"([0-9a-f]{" + length + "})\"").matcher(json);
        if (!match.find()) throw new IOException("Invalid peer proof");
        return match.group(1);
    }
    static String hex(byte[] bytes) {
        StringBuilder result = new StringBuilder();
        for (byte value : bytes) result.append(String.format(java.util.Locale.ROOT, "%02x", value & 255));
        return result.toString();
    }
    String proof(String value) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256"); mac.init(new SecretKeySpec(key, "HmacSHA256"));
        return hex(mac.doFinal(value.getBytes(StandardCharsets.UTF_8)));
    }
    private static boolean equal(String a, String b) { return MessageDigest.isEqual(a.getBytes(StandardCharsets.US_ASCII), b.getBytes(StandardCharsets.US_ASCII)); }
    static void send(Socket socket, String value) throws IOException { socket.getOutputStream().write((value + "\n").getBytes(StandardCharsets.UTF_8)); }
    static String line(InputStream input) throws IOException {
        ByteArrayOutputStream value = new ByteArrayOutputStream();
        for (int i = 0; i < 2048; i++) { int b = input.read(); if (b < 0) throw new IOException("Peer closed"); if (b == 10) return value.toString(StandardCharsets.UTF_8.name()); value.write(b); }
        throw new IOException("Probe frame too large");
    }
    private static byte[] readExactly(InputStream input, int length) throws IOException {
        byte[] data = new byte[length]; int offset = 0;
        while (offset < length) { int count = input.read(data, offset, length - offset); if (count < 0) throw new IOException("Mapping server closed"); offset += count; }
        return data;
    }
    @Override public void close() {
        closed = true;
        ServerSocket listening = listener;
        if (listening != null) try { listening.close(); } catch (IOException ignored) {}
        if (udp != null) udp.close();
        synchronized (sockets) { for (Socket socket : sockets) try { socket.close(); } catch (IOException ignored) {} sockets.clear(); }
    }
}
