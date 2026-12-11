package com.workstep.android;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.StandardProtocolFamily;
import java.nio.ByteBuffer;
import java.nio.channels.DatagramChannel;
import java.nio.channels.SelectionKey;
import java.nio.channels.Selector;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Iterator;
import java.util.List;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** Fixed authenticated UDP probes; one selector, bounded sockets and packet rate. */
final class UdpMultiProbe implements AutoCloseable {
    private final byte[] key;
    private final List<DatagramChannel> channels = new ArrayList<>();
    final List<Integer> candidatePorts = new ArrayList<>(4);
    private final Selector selector;
    private volatile boolean closed;
    String host = "", peer = "", stage = "mapping";
    int port, opened, sent, received, validReceived;
    boolean authenticated;
    long rtt;

    UdpMultiProbe(String secret) throws IOException {
        if (!secret.matches("[0-9a-f]{64}")) throw new IllegalArgumentException("Invalid key");
        key = new byte[32];
        for (int i=0; i<32; i++) key[i]=(byte)Integer.parseInt(secret.substring(i*2,i*2+2),16);
        selector = Selector.open();
    }

    private synchronized DatagramChannel channel() throws IOException {
        if (closed) throw new IOException("Cancelled");
        DatagramChannel c = DatagramChannel.open(StandardProtocolFamily.INET);
        try {
            // Let the INET channel select its own IPv4 wildcard and ephemeral port.
            c.bind(null);
            channels.add(c);
            opened++;
            return c;
        } catch (IOException | RuntimeException error) {
            c.close();
            throw error;
        }
    }

    void prepare(InetSocketAddress... observers) throws Exception {
        IOException lastError = new IOException("No UDP mapping");
        for (int index = 0; index < 2; index++) {
            DatagramChannel c = channel();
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
            if (index == 0 && candidatePorts.isEmpty()) throw lastError;
        }
        stage = "ready";
    }

    byte[] frame(char kind, byte[] nonce) throws Exception {
        byte[] body = ByteBuffer.allocate(21).put(new byte[]{'W','S','U','1'}).put((byte)kind).put(nonce).array();
        Mac mac = Mac.getInstance("HmacSHA256"); mac.init(new SecretKeySpec(key,"HmacSHA256"));
        return ByteBuffer.allocate(53).put(body).put(mac.doFinal(body)).array();
    }

    private char verify(byte[] data) throws Exception {
        if (data.length != 53 || data[0]!='W' || data[1]!='S' || data[2]!='U' || data[3]!='1') return 0;
        char kind = (char)data[4];
        if ("PCSADF".indexOf(kind)<0) return 0;
        return MessageDigest.isEqual(data,frame(kind,Arrays.copyOfRange(data,5,21))) ? kind : 0;
    }

    private void send(DatagramChannel c, byte[] packet, InetSocketAddress target) throws IOException {
        if (c.send(ByteBuffer.wrap(packet),target)>0) sent++;
    }

    long punch(String address, int targetPort) throws Exception {
        InetAddress ip = InetAddress.getByName(address);
        if (!address.matches("[0-9.]{7,15}") || ip.getAddress().length!=4 || ip.isAnyLocalAddress()
                || ip.isMulticastAddress() || targetPort<1 || targetPort>65535) throw new IOException("Invalid peer");
        // Private targets are allowed only for a local observer (unit/integration tests).
        InetAddress mapped = InetAddress.getByName(host);
        if (!(mapped.isLoopbackAddress() || mapped.isSiteLocalAddress())
                && (ip.isLoopbackAddress() || ip.isSiteLocalAddress() || ip.isLinkLocalAddress())) throw new IOException("Invalid peer");
        InetSocketAddress target = new InetSocketAddress(ip,targetPort);
        byte[] nonce = new byte[16]; new SecureRandom().nextBytes(nonce);
        byte[] hello=frame('C',nonce), ack=frame('A',nonce), finish=frame('F',nonce);
        long started=System.nanoTime(), deadline=started+38_000_000_000L, nextSend=0, doneAt=0, ackAt=0;
        int cursor=0;
        DatagramChannel selected=null;
        stage="probing";
        // Establish the peer-facing mappings on the measured sockets first.
        for (DatagramChannel measured : channels) send(measured, hello, target);
        while (!closed && System.nanoTime()<deadline) {
            long now=System.nanoTime();
            if (now>=nextSend) {
                if (selected!=null) {
                    send(selected,doneAt==0 ? ack : finish,target);
                    nextSend=now+100_000_000L;
                    if (doneAt!=0 && now-doneAt>=1_000_000_000L) {
                        authenticated=true; stage="complete"; return rtt;
                    }
                } else {
                    if (opened<256) {
                        try { DatagramChannel c=channel(); c.configureBlocking(false); c.register(selector,SelectionKey.OP_READ); }
                        catch (IOException error) { if (opened<2) throw error; }
                    }
                    send(channels.get(cursor++%opened),hello,target);
                    nextSend=now+8_000_000L;
                }
            }
            selector.select(5);
            Iterator<SelectionKey> keys=selector.selectedKeys().iterator();
            while (keys.hasNext()) {
                SelectionKey item=keys.next(); keys.remove();
                DatagramChannel c=(DatagramChannel)item.channel();
                ByteBuffer buffer=ByteBuffer.allocate(512);
                InetSocketAddress source=(InetSocketAddress)c.receive(buffer);
                if (source==null) continue;
                received++;
                if (!source.equals(target)) continue;
                byte[] data=Arrays.copyOf(buffer.array(),buffer.position());
                char kind=verify(data);
                if (kind==0) continue;
                validReceived++;
                if (kind=='P' && selected==null) send(c,hello,target);
                else if (Arrays.equals(nonce,Arrays.copyOfRange(data,5,21))) {
                    if (kind=='S' && (selected==null || selected==c)) {
                        selected=c; peer=address+":"+targetPort; stage="verifying";
                        if (ackAt==0) ackAt=System.nanoTime();
                        send(c,ack,target);
                    } else if (kind=='D' && selected==c && ackAt!=0) {
                        if (doneAt==0) { doneAt=System.nanoTime(); rtt=(doneAt-ackAt)/1_000_000L; }
                        send(c,finish,target);
                    }
                }
            }
        }
        throw new IOException(closed ? "Cancelled" : "UDP probe timed out");
    }

    @Override public synchronized void close() {
        closed=true;
        selector.wakeup();
        for (DatagramChannel c:channels) try { c.close(); } catch (IOException ignored) {}
        try { selector.close(); } catch (IOException ignored) {}
    }
}
