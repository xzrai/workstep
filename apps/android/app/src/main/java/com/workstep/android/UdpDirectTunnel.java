package com.workstep.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.StandardProtocolFamily;
import java.nio.ByteBuffer;
import java.nio.channels.ClosedChannelException;
import java.nio.channels.DatagramChannel;
import java.nio.channels.SelectionKey;
import java.nio.channels.Selector;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * Multi-socket UDP hard-NAT punch (WSU2) + AES-256-GCM reliable ordered channel (WSD2).
 * Wire-compatible with apps/daemon/services/webrtc_p2p/udp_direct.py.
 */
final class UdpDirectTunnel implements AutoCloseable {
    interface Listener {
        void onOpen(String peer, long rttMs);
        void onText(String text);
        void onBytes(byte[] data);
        void onClosed(String reason);
    }

    private static final int KIND_TEXT_PART = 0x10;
    private static final int KIND_TEXT_END = 0x11;
    private static final int KIND_BIN_PART = 0x12;
    private static final int KIND_BIN_END = 0x13;
    private static final int KIND_ACK = 0x20;
    private static final int KIND_PING = 0x30;
    private static final int KIND_PONG = 0x31;
    private static final int KIND_CLOSE = 0x40;

    private static final int HEADER_LEN = 26;
    private static final int MAX_PAYLOAD = 1360;
    private static final int SEND_WINDOW = 256;
    private static final int REPLAY_WINDOW_BITS = 256;
    private static final int MAX_OOS_SEGMENTS = 1024;
    private static final int MAX_REASSEMBLED = 16 * 1024 * 1024;
    private static final long INITIAL_RTO_NS = 100_000_000L;
    private static final long MAX_RTO_NS = 1_500_000_000L;
    private static final long KEEPALIVE_NS = 5_000_000_000L;
    private static final long IDLE_TIMEOUT_NS = 35_000_000_000L;

    private static final class PendingMsg {
        final byte[] data;
        final boolean binary;
        PendingMsg(byte[] data, boolean binary) { this.data = data; this.binary = binary; }
    }

    private static final class PendingSeg {
        final int kind;
        final byte[] payload;
        PendingSeg(int kind, byte[] payload) { this.kind = kind; this.payload = payload; }
    }

    private static final class Inflight {
        final long msgSeq;
        final int kind;
        final byte[] payload;
        long sentAtNs;
        long rtoNs;
        int laterAcks;
        boolean fastRetransmitted;
        Inflight(long msgSeq, int kind, byte[] payload, long sentAtNs, long rtoNs) {
            this.msgSeq = msgSeq; this.kind = kind; this.payload = payload;
            this.sentAtNs = sentAtNs; this.rtoNs = rtoNs;
        }
    }

    private static final class OosSeg {
        final int kind;
        final byte[] payload;
        OosSeg(int kind, byte[] payload) { this.kind = kind; this.payload = payload; }
    }

    private final byte[] masterKey;
    private final List<DatagramChannel> punchChannels = new ArrayList<>();
    final List<Integer> candidatePorts = new ArrayList<>(4);
    private final Selector selector;
    private final ArrayDeque<PendingMsg> outboundQueue = new ArrayDeque<>();
    private final Object queueLock = new Object();

    private volatile boolean closed;
    private volatile boolean running;
    private volatile Thread ioThread;
    String host = "";
    int port;

    // Post-handshake encrypted channel state (owned by tunnel I/O thread).
    private DatagramChannel activeChannel;
    private InetSocketAddress remoteTarget;
    private SecretKeySpec sendKeySpec;
    private SecretKeySpec recvKeySpec;
    private Cipher sendCipher;
    private Cipher recvCipher;
    private long sendPktSeq = 0;
    private long recvMaxPktSeq = 0;
    private final long[] recvReplayWindow = new long[4]; // 256-bit anti-replay bitmap
    private long nextSendMsgSeq = 1;
    private long recvAckSeq = 0;
    private final LinkedHashMap<Long, Inflight> inflight = new LinkedHashMap<>();
    private final ArrayDeque<PendingSeg> pendingSegments = new ArrayDeque<>();
    private final HashMap<Long, OosSeg> recvOos = new HashMap<>();
    private final ByteArrayOutputStream reassembly = new ByteArrayOutputStream();
    private boolean ackDirty;
    private int unackedRx;

    UdpDirectTunnel(String secretHex) throws IOException {
        if (secretHex == null || !secretHex.matches("[0-9a-f]{64}")) {
            throw new IllegalArgumentException("Invalid direct secret");
        }
        masterKey = new byte[32];
        for (int i = 0; i < 32; i++) {
            masterKey[i] = (byte) Integer.parseInt(secretHex.substring(i * 2, i * 2 + 2), 16);
        }
        selector = Selector.open();
    }

    private synchronized DatagramChannel openChannel() throws IOException {
        if (closed) throw new IOException("Cancelled");
        DatagramChannel c = DatagramChannel.open(StandardProtocolFamily.INET);
        try {
            c.bind(null);
            punchChannels.add(c);
            return c;
        } catch (IOException | RuntimeException error) {
            c.close();
            throw error;
        }
    }

    void prepare(InetSocketAddress... observers) throws Exception {
        IOException lastError = new IOException("No UDP mapping");
        for (int i = 0; i < 2; i++) {
            DatagramChannel c = openChannel();
            for (InetSocketAddress observer : observers) {
                try {
                    InetSocketAddress mapped = TcpProbeSocket.observeUdp(c.socket(), observer.getHostString(), observer.getPort());
                    String mappedHost = mapped.getAddress().getHostAddress();
                    if (candidatePorts.isEmpty()) {
                        host = mappedHost;
                        port = mapped.getPort();
                    }
                    if (host.equals(mappedHost) && !candidatePorts.contains(mapped.getPort())) {
                        candidatePorts.add(mapped.getPort());
                    }
                } catch (IOException error) {
                    if (closed) throw error;
                    lastError = error;
                }
            }
            c.configureBlocking(false);
            c.register(selector, SelectionKey.OP_READ);
            if (i == 0 && candidatePorts.isEmpty()) throw lastError;
        }
    }

    private static byte[] hmacSha256(byte[] key, byte[]... parts) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        for (byte[] p : parts) mac.update(p);
        return mac.doFinal();
    }

    private byte[] encodeHandshakeC(byte[] clientNonce) throws Exception {
        byte[] body = ByteBuffer.allocate(21).put(new byte[]{'W','S','U','2','C'}).put(clientNonce).array();
        byte[] tag = hmacSha256(masterKey, body);
        return ByteBuffer.allocate(53).put(body).put(tag).array();
    }

    private boolean isValidHandshakeP(byte[] data) throws Exception {
        if (data.length != 53 || data[0]!='W' || data[1]!='S' || data[2]!='U' || data[3]!='2' || data[4]!='P') return false;
        byte[] expected = hmacSha256(masterKey, Arrays.copyOfRange(data, 0, 21));
        return MessageDigest.isEqual(expected, Arrays.copyOfRange(data, 21, 53));
    }

    private byte[] decodeHandshakeS(byte[] data, byte[] expectedClientNonce) throws Exception {
        if (data.length != 69 || data[0]!='W' || data[1]!='S' || data[2]!='U' || data[3]!='2' || data[4]!='S') return null;
        if (!MessageDigest.isEqual(Arrays.copyOfRange(data, 5, 21), expectedClientNonce)) return null;
        byte[] expected = hmacSha256(masterKey, Arrays.copyOfRange(data, 0, 37));
        if (!MessageDigest.isEqual(expected, Arrays.copyOfRange(data, 37, 69))) return null;
        return Arrays.copyOfRange(data, 21, 37);
    }

    void sendText(String text) throws IOException {
        enqueue(text.getBytes(StandardCharsets.UTF_8), false);
    }

    void sendBytes(byte[] data) throws IOException {
        enqueue(Arrays.copyOf(data, data.length), true);
    }

    private void enqueue(byte[] raw, boolean binary) throws IOException {
        if (closed) throw new IOException("Tunnel closed");
        synchronized (queueLock) {
            if (outboundQueue.size() > 2048) throw new IOException("Outbound queue full");
            outboundQueue.addLast(new PendingMsg(raw, binary));
        }
        selector.wakeup();
    }

    void connectAndRun(String remoteAddress, int remotePort, Listener listener) throws Exception {
        InetAddress ip = InetAddress.getByName(remoteAddress);
        if (!remoteAddress.matches("[0-9.]{7,15}") || ip.getAddress().length != 4 || ip.isAnyLocalAddress()
                || ip.isMulticastAddress() || remotePort < 1 || remotePort > 65535) {
            throw new IOException("Invalid peer");
        }
        InetAddress mapped = InetAddress.getByName(host);
        if (!(mapped.isLoopbackAddress() || mapped.isSiteLocalAddress())
                && (ip.isLoopbackAddress() || ip.isSiteLocalAddress() || ip.isLinkLocalAddress())) {
            throw new IOException("Invalid peer");
        }
        remoteTarget = new InetSocketAddress(ip, remotePort);

        byte[] clientNonce = new byte[16];
        new SecureRandom().nextBytes(clientNonce);
        byte[] cFrame = encodeHandshakeC(clientNonce);

        // Phase 1: 256-socket punch until valid WSU2 'S' arrives.
        long deadline = System.nanoTime() + 36_000_000_000L;
        long nextSend = 0;
        int cursor = 0;
        DatagramChannel winner = null;
        byte[] serverNonce = null;

        for (DatagramChannel measured : punchChannels) {
            measured.send(ByteBuffer.wrap(cFrame), remoteTarget);
        }
        ByteBuffer rxBuf = ByteBuffer.allocate(2048);
        while (!closed && winner == null && System.nanoTime() < deadline) {
            long now = System.nanoTime();
            if (now >= nextSend) {
                if (punchChannels.size() < 256) {
                    try {
                        DatagramChannel c = openChannel();
                        c.configureBlocking(false);
                        c.register(selector, SelectionKey.OP_READ);
                    } catch (IOException error) {
                        if (punchChannels.size() < 2) throw error;
                    }
                }
                punchChannels.get(cursor++ % punchChannels.size()).send(ByteBuffer.wrap(cFrame), remoteTarget);
                nextSend = now + 8_000_000L;
            }
            selector.select(5);
            Iterator<SelectionKey> keys = selector.selectedKeys().iterator();
            while (keys.hasNext()) {
                SelectionKey key = keys.next();
                keys.remove();
                DatagramChannel c = (DatagramChannel) key.channel();
                rxBuf.clear();
                InetSocketAddress src = (InetSocketAddress) c.receive(rxBuf);
                if (src == null || !src.equals(remoteTarget)) continue;
                rxBuf.flip();
                byte[] pkt = new byte[rxBuf.remaining()];
                rxBuf.get(pkt);
                if (isValidHandshakeP(pkt)) {
                    c.send(ByteBuffer.wrap(cFrame), remoteTarget);
                    continue;
                }
                byte[] decodedS = decodeHandshakeS(pkt, clientNonce);
                if (decodedS != null) {
                    winner = c;
                    serverNonce = decodedS;
                    break;
                }
            }
        }
        if (winner == null || serverNonce == null) {
            throw new IOException(closed ? "Cancelled" : "UDP direct handshake timed out");
        }

        // Release all 255 non-winning sockets immediately!
        synchronized (this) {
            activeChannel = winner;
            try {
                winner.socket().setReceiveBufferSize(1024 * 1024);
                winner.socket().setSendBufferSize(1024 * 1024);
            } catch (IOException ignored) {}
            for (DatagramChannel c : punchChannels) {
                if (c != winner) {
                    try { c.close(); } catch (IOException ignored) {}
                }
            }
            punchChannels.clear();
            punchChannels.add(winner);
        }

        byte[] c2s = hmacSha256(masterKey, "c2s".getBytes(StandardCharsets.US_ASCII), clientNonce, serverNonce);
        byte[] s2c = hmacSha256(masterKey, "s2c".getBytes(StandardCharsets.US_ASCII), clientNonce, serverNonce);
        sendKeySpec = new SecretKeySpec(c2s, "AES");
        recvKeySpec = new SecretKeySpec(s2c, "AES");
        sendCipher = Cipher.getInstance("AES/GCM/NoPadding");
        recvCipher = Cipher.getInstance("AES/GCM/NoPadding");

        // Send initial encrypted PING to confirm decryption on server and measure RTT.
        ioThread = Thread.currentThread();
        long pingSentAt = System.nanoTime();
        running = true;
        emitWire(KIND_PING, 0, new byte[0]);
        boolean opened = false;
        long lastRx = System.nanoTime();
        long lastPing = lastRx;
        String closeReason = "closed";

        try {
            while (!closed) {
                drainOutbound();
                selector.select(10);
                long now = System.nanoTime();
                Iterator<SelectionKey> keys = selector.selectedKeys().iterator();
                while (keys.hasNext()) {
                    SelectionKey key = keys.next();
                    keys.remove();
                    if (!key.isValid()) continue;
                    while (true) {
                        rxBuf.clear();
                        InetSocketAddress src;
                        try {
                            src = (InetSocketAddress) activeChannel.receive(rxBuf);
                        } catch (IOException error) {
                            if (!closed && isTransientSocketError(error)) break;
                            throw error;
                        }
                        if (src == null) break;
                        if (!src.equals(remoteTarget)) continue;
                        rxBuf.flip();
                        byte[] pkt = new byte[rxBuf.remaining()];
                        rxBuf.get(pkt);
                        if (pkt.length < HEADER_LEN + 16 || pkt[0]!='W' || pkt[1]!='S' || pkt[2]!='D' || pkt[3]!='2') {
                            // Server may still retransmit S until it receives our first WSD2 packet.
                            if (!opened) emitWire(KIND_PING, 0, new byte[0]);
                            continue;
                        }
                        if (handleWsd2(pkt, listener)) {
                            lastRx = now;
                            if (!opened) {
                                opened = true;
                                long rttMs = Math.max(0, (now - pingSentAt) / 1_000_000L);
                                listener.onOpen(remoteAddress + ":" + remotePort, rttMs);
                            }
                        }
                    }
                }
                if (closed) break;
                if (!opened && now - pingSentAt > 10_000_000_000L) {
                    throw new IOException("Encrypted confirmation timed out");
                }
                if (opened && now - lastRx > IDLE_TIMEOUT_NS) {
                    closeReason = "idle_timeout";
                    break;
                }
                if (ackDirty) {
                    emitWire(KIND_ACK, 0, new byte[0]);
                }
                int retransmitted = 0;
                for (Inflight seg : inflight.values()) {
                    if (now - seg.sentAtNs >= seg.rtoNs) {
                        seg.sentAtNs = now;
                        seg.laterAcks = 0;
                        seg.fastRetransmitted = false;
                        seg.rtoNs = Math.min(MAX_RTO_NS, (seg.rtoNs * 3) / 2);
                        emitWire(seg.kind, seg.msgSeq, seg.payload);
                        if (++retransmitted >= 24) break;
                    }
                }
                if (!opened && now - lastPing >= 200_000_000L) {
                    lastPing = now;
                    emitWire(KIND_PING, 0, new byte[0]);
                } else if (opened && now - lastPing >= KEEPALIVE_NS) {
                    lastPing = now;
                    emitWire(KIND_PING, 0, new byte[0]);
                }
            }
        } finally {
            if (opened) {
                try { emitWire(KIND_CLOSE, 0, new byte[0]); } catch (Exception ignored) {}
            }
            running = false;
            ioThread = null;
            if (opened) {
                listener.onClosed(closeReason);
            }
        }
    }

    private void drainOutbound() throws Exception {
        while (!closed && inflight.size() < SEND_WINDOW) {
            if (pendingSegments.isEmpty()) {
                PendingMsg msg;
                synchronized (queueLock) {
                    msg = outboundQueue.pollFirst();
                }
                if (msg == null) return;
                int total = msg.data.length;
                int chunks = Math.max(1, (total + MAX_PAYLOAD - 1) / MAX_PAYLOAD);
                int partKind = msg.binary ? KIND_BIN_PART : KIND_TEXT_PART;
                int endKind = msg.binary ? KIND_BIN_END : KIND_TEXT_END;
                for (int i = 0; i < chunks; i++) {
                    int start = i * MAX_PAYLOAD;
                    int end = Math.min(total, start + MAX_PAYLOAD);
                    byte[] slice = total == 0 ? new byte[0] : Arrays.copyOfRange(msg.data, start, end);
                    int kind = (i == chunks - 1) ? endKind : partKind;
                    pendingSegments.addLast(new PendingSeg(kind, slice));
                }
            }
            PendingSeg seg = pendingSegments.pollFirst();
            if (seg == null) return;
            long seq = nextSendMsgSeq++;
            inflight.put(seq, new Inflight(seq, seg.kind, seg.payload, System.nanoTime(), INITIAL_RTO_NS));
            emitWire(seg.kind, seq, seg.payload);
        }
    }

    private long computeSackMask() {
        long mask = 0;
        for (int bit = 0; bit < 32; bit++) {
            if (recvOos.containsKey(recvAckSeq + 1L + bit)) {
                mask |= (1L << bit);
            }
        }
        return mask;
    }

    static boolean isTransientSocketError(IOException error) {
        return !(error instanceof ClosedChannelException);
    }

    private void emitWire(int kind, long msgSeq, byte[] payload) throws Exception {
        if (activeChannel == null) return;
        ackDirty = false;
        unackedRx = 0;
        long pktSeq = ++sendPktSeq;
        ByteBuffer hdr = ByteBuffer.allocate(HEADER_LEN);
        hdr.put(new byte[]{'W','S','D','2'});
        hdr.put((byte) kind);
        hdr.put((byte) 0);
        hdr.putLong(pktSeq);
        hdr.putInt((int) (msgSeq & 0xFFFFFFFFL));
        hdr.putInt((int) (recvAckSeq & 0xFFFFFFFFL));
        hdr.putInt((int) (computeSackMask() & 0xFFFFFFFFL));
        byte[] headerBytes = hdr.array();

        byte[] nonce = ByteBuffer.allocate(12).put(new byte[]{'W','S','D','2'}).putLong(pktSeq).array();
        sendCipher.init(Cipher.ENCRYPT_MODE, sendKeySpec, new GCMParameterSpec(128, nonce));
        sendCipher.updateAAD(headerBytes);
        byte[] encrypted = sendCipher.doFinal(payload);

        ByteBuffer wire = ByteBuffer.allocate(HEADER_LEN + encrypted.length);
        wire.put(headerBytes).put(encrypted).flip();
        try {
            activeChannel.send(wire, remoteTarget);
        } catch (IOException error) {
            if (!closed && running && isTransientSocketError(error)) {
                return;
            }
            throw error;
        }
    }

    private boolean isReplaySeen(long diff) {
        if (diff >= REPLAY_WINDOW_BITS) return true;
        int word = (int) (diff >>> 6);
        int bit = (int) (diff & 63L);
        return (recvReplayWindow[word] & (1L << bit)) != 0;
    }

    private void markReplay(long pktSeq) {
        if (pktSeq > recvMaxPktSeq) {
            long shift = pktSeq - recvMaxPktSeq;
            if (shift >= REPLAY_WINDOW_BITS) {
                Arrays.fill(recvReplayWindow, 0L);
            } else {
                int wordShift = (int) (shift >>> 6);
                int bitShift = (int) (shift & 63L);
                for (int i = 3; i >= 0; i--) {
                    long v = (i - wordShift >= 0) ? recvReplayWindow[i - wordShift] : 0L;
                    if (bitShift != 0) {
                        long carry = (i - wordShift - 1 >= 0) ? (recvReplayWindow[i - wordShift - 1] >>> (64 - bitShift)) : 0L;
                        v = (v << bitShift) | carry;
                    }
                    recvReplayWindow[i] = v;
                }
            }
            recvReplayWindow[0] |= 1L;
            recvMaxPktSeq = pktSeq;
        } else {
            long diff = recvMaxPktSeq - pktSeq;
            int word = (int) (diff >>> 6);
            int bit = (int) (diff & 63L);
            recvReplayWindow[word] |= (1L << bit);
        }
    }

    private boolean handleWsd2(byte[] packet, Listener listener) {
        ByteBuffer hdr = ByteBuffer.wrap(packet, 0, HEADER_LEN);
        hdr.position(4);
        int kind = hdr.get() & 0xFF;
        hdr.get(); // flags
        long pktSeq = hdr.getLong();
        long msgSeq = hdr.getInt() & 0xFFFFFFFFL;
        long ackSeq = hdr.getInt() & 0xFFFFFFFFL;
        long sackMask = hdr.getInt() & 0xFFFFFFFFL;
        if (pktSeq <= 0) return false;
        if (pktSeq <= recvMaxPktSeq && isReplaySeen(recvMaxPktSeq - pktSeq)) return false;
        byte[] payload;
        try {
            byte[] headerBytes = Arrays.copyOfRange(packet, 0, HEADER_LEN);
            byte[] nonce = ByteBuffer.allocate(12).put(new byte[]{'W','S','D','2'}).putLong(pktSeq).array();
            recvCipher.init(Cipher.DECRYPT_MODE, recvKeySpec, new GCMParameterSpec(128, nonce));
            recvCipher.updateAAD(headerBytes);
            payload = recvCipher.doFinal(packet, HEADER_LEN, packet.length - HEADER_LEN);
        } catch (Exception badTag) {
            return false;
        }

        markReplay(pktSeq);

        ArrayList<Long> newlyAcked = null;
        Iterator<Long> it = inflight.keySet().iterator();
        while (it.hasNext()) {
            long seq = it.next();
            if (seq <= ackSeq) {
                it.remove();
                if (newlyAcked == null) newlyAcked = new ArrayList<>();
                newlyAcked.add(seq);
            }
        }
        if (sackMask != 0) {
            for (int bit = 0; bit < 32; bit++) {
                if ((sackMask & (1L << bit)) != 0) {
                    long sackedSeq = ackSeq + 1L + bit;
                    if (inflight.remove(sackedSeq) != null) {
                        if (newlyAcked == null) newlyAcked = new ArrayList<>();
                        newlyAcked.add(sackedSeq);
                    }
                }
            }
        }
        if (newlyAcked != null && !inflight.isEmpty()) {
            long nowNs = System.nanoTime();
            int fastSent = 0;
            for (Inflight seg : inflight.values()) {
                for (long ackedSeq : newlyAcked) {
                    if (ackedSeq > seg.msgSeq) seg.laterAcks++;
                }
                if (seg.laterAcks >= 3 && !seg.fastRetransmitted) {
                    seg.fastRetransmitted = true;
                    seg.sentAtNs = nowNs;
                    try { emitWire(seg.kind, seg.msgSeq, seg.payload); } catch (Exception ignored) {}
                    if (++fastSent >= 8) break;
                }
            }
        }

        if (kind == KIND_CLOSE) {
            closed = true;
            return true;
        }
        if (kind == KIND_PING) {
            try { emitWire(KIND_PONG, 0, new byte[0]); } catch (Exception ignored) {}
            return true;
        }
        if (kind == KIND_ACK || kind == KIND_PONG) {
            return true;
        }
        if (kind == KIND_TEXT_PART || kind == KIND_TEXT_END || kind == KIND_BIN_PART || kind == KIND_BIN_END) {
            if (msgSeq > recvAckSeq && !recvOos.containsKey(msgSeq) && recvOos.size() < MAX_OOS_SEGMENTS) {
                recvOos.put(msgSeq, new OosSeg(kind, payload));
            }
            while (recvOos.containsKey(recvAckSeq + 1L)) {
                recvAckSeq += 1L;
                OosSeg seg = recvOos.remove(recvAckSeq);
                acceptOrderedSegment(seg, listener);
            }
            ackDirty = true;
            unackedRx++;
            if (unackedRx >= 8 || msgSeq > recvAckSeq) {
                try { emitWire(KIND_ACK, 0, new byte[0]); } catch (Exception ignored) {}
            }
        }
        return true;
    }

    private void acceptOrderedSegment(OosSeg seg, Listener listener) {
        if (reassembly.size() + seg.payload.length > MAX_REASSEMBLED) {
            reassembly.reset();
            closed = true;
            return;
        }
        reassembly.write(seg.payload, 0, seg.payload.length);
        if (seg.kind == KIND_TEXT_END) {
            String text = new String(reassembly.toByteArray(), StandardCharsets.UTF_8);
            reassembly.reset();
            listener.onText(text);
        } else if (seg.kind == KIND_BIN_END) {
            byte[] full = reassembly.toByteArray();
            reassembly.reset();
            listener.onBytes(full);
        }
    }

    @Override
    public void close() {
        closed = true;
        selector.wakeup();
        if (running && Thread.currentThread() != ioThread) {
            long waitUntil = System.nanoTime() + 80_000_000L;
            while (running && System.nanoTime() < waitUntil) {
                try {
                    Thread.sleep(5);
                } catch (InterruptedException ignored) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        }
        synchronized (this) {
            for (DatagramChannel c : punchChannels) {
                try { c.close(); } catch (IOException ignored) {}
            }
            punchChannels.clear();
            try { selector.close(); } catch (IOException ignored) {}
        }
    }
}
