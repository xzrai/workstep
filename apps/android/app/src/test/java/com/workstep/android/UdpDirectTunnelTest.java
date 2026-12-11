package com.workstep.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.PortUnreachableException;
import java.nio.ByteBuffer;
import java.nio.channels.ClosedChannelException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import org.junit.Test;

public class UdpDirectTunnelTest {
    private static byte[] hmacSha256(byte[] key, byte[]... parts) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        for (byte[] part : parts) mac.update(part);
        return mac.doFinal();
    }

    @Test
    public void classifiesTransientSendErrorsWithoutTreatingClosedChannelAsTransient() {
        assertTrue(UdpDirectTunnel.isTransientSocketError(new IOException("Operation not permitted")));
        assertTrue(UdpDirectTunnel.isTransientSocketError(new PortUnreachableException()));
        assertFalse(UdpDirectTunnel.isTransientSocketError(new ClosedChannelException()));
    }

    @Test
    public void closeDeliversEncryptedCloseFrameBeforeShuttingDownChannel() throws Exception {
        String secretHex = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
        byte[] masterKey = new byte[32];
        for (int i = 0; i < 32; i++) {
            masterKey[i] = (byte) Integer.parseInt(secretHex.substring(i * 2, i * 2 + 2), 16);
        }

        CountDownLatch peerReceivedClose = new CountDownLatch(1);
        CountDownLatch clientOpened = new CountDownLatch(1);
        AtomicBoolean peerFailed = new AtomicBoolean(false);
        AtomicReference<Throwable> clientError = new AtomicReference<>();

        try (DatagramSocket serverSock = new DatagramSocket(0, InetAddress.getByName("127.0.0.1"));
             UdpDirectTunnel tunnel = new UdpDirectTunnel(secretHex)) {
            serverSock.setSoTimeout(3000);
            tunnel.host = "127.0.0.1";
            tunnel.port = 40000;

            Thread serverThread = new Thread(() -> {
                try {
                    byte[] buf = new byte[2048];
                    DatagramPacket pkt = new DatagramPacket(buf, buf.length);
                    byte[] clientNonce = null;
                    byte[] serverNonce = new byte[16];
                    Arrays.fill(serverNonce, (byte) 0x5A);
                    InetAddress clientAddr = null;
                    int clientPort = 0;
                    while (clientNonce == null) {
                        serverSock.receive(pkt);
                        byte[] raw = Arrays.copyOf(pkt.getData(), pkt.getLength());
                        if (raw.length == 53 && raw[0] == 'W' && raw[1] == 'S' && raw[2] == 'U' && raw[3] == '2' && raw[4] == 'C') {
                            clientNonce = Arrays.copyOfRange(raw, 5, 21);
                            clientAddr = pkt.getAddress();
                            clientPort = pkt.getPort();
                            byte[] body = ByteBuffer.allocate(37)
                                    .put(new byte[]{'W', 'S', 'U', '2', 'S'})
                                    .put(clientNonce)
                                    .put(serverNonce)
                                    .array();
                            byte[] tag = hmacSha256(masterKey, body);
                            byte[] sFrame = ByteBuffer.allocate(69).put(body).put(tag).array();
                            serverSock.send(new DatagramPacket(sFrame, sFrame.length, clientAddr, clientPort));
                        }
                    }

                    byte[] c2s = hmacSha256(masterKey, "c2s".getBytes(StandardCharsets.US_ASCII), clientNonce, serverNonce);
                    byte[] s2c = hmacSha256(masterKey, "s2c".getBytes(StandardCharsets.US_ASCII), clientNonce, serverNonce);
                    SecretKeySpec recvKey = new SecretKeySpec(c2s, "AES");
                    SecretKeySpec sendKey = new SecretKeySpec(s2c, "AES");
                    Cipher recvCipher = Cipher.getInstance("AES/GCM/NoPadding");
                    Cipher sendCipher = Cipher.getInstance("AES/GCM/NoPadding");
                    long sendSeq = 0;

                    while (peerReceivedClose.getCount() > 0) {
                        serverSock.receive(pkt);
                        byte[] raw = Arrays.copyOf(pkt.getData(), pkt.getLength());
                        if (raw.length < 42 || raw[0] != 'W' || raw[1] != 'S' || raw[2] != 'D' || raw[3] != '2') continue;
                        ByteBuffer hdr = ByteBuffer.wrap(raw, 0, 26);
                        hdr.position(4);
                        int kind = hdr.get() & 0xFF;
                        hdr.get();
                        long pktSeq = hdr.getLong();
                        byte[] nonce = ByteBuffer.allocate(12).put(new byte[]{'W', 'S', 'D', '2'}).putLong(pktSeq).array();
                        recvCipher.init(Cipher.DECRYPT_MODE, recvKey, new GCMParameterSpec(128, nonce));
                        recvCipher.updateAAD(Arrays.copyOfRange(raw, 0, 26));
                        recvCipher.doFinal(raw, 26, raw.length - 26);

                        if (kind == 0x30) { // PING -> reply PONG
                            long outSeq = ++sendSeq;
                            byte[] outHdr = ByteBuffer.allocate(26)
                                    .put(new byte[]{'W', 'S', 'D', '2'})
                                    .put((byte) 0x31)
                                    .put((byte) 0)
                                    .putLong(outSeq)
                                    .putInt(0)
                                    .putInt(0)
                                    .putInt(0)
                                    .array();
                            byte[] outNonce = ByteBuffer.allocate(12).put(new byte[]{'W', 'S', 'D', '2'}).putLong(outSeq).array();
                            sendCipher.init(Cipher.ENCRYPT_MODE, sendKey, new GCMParameterSpec(128, outNonce));
                            sendCipher.updateAAD(outHdr);
                            byte[] ct = sendCipher.doFinal(new byte[0]);
                            byte[] wire = ByteBuffer.allocate(26 + ct.length).put(outHdr).put(ct).array();
                            serverSock.send(new DatagramPacket(wire, wire.length, clientAddr, clientPort));
                        } else if (kind == 0x40) { // CLOSE
                            peerReceivedClose.countDown();
                        }
                    }
                } catch (Throwable err) {
                    peerFailed.set(true);
                }
            }, "udp-test-peer");
            serverThread.start();

            Thread clientThread = new Thread(() -> {
                try {
                    tunnel.connectAndRun("127.0.0.1", serverSock.getLocalPort(), new UdpDirectTunnel.Listener() {
                        @Override public void onOpen(String peer, long rttMs) { clientOpened.countDown(); }
                        @Override public void onText(String text) {}
                        @Override public void onBytes(byte[] data) {}
                        @Override public void onClosed(String reason) {}
                    });
                } catch (Throwable err) {
                    clientError.set(err);
                }
            }, "udp-test-client");
            clientThread.start();

            assertTrue("Client tunnel should open", clientOpened.await(3, TimeUnit.SECONDS));
            tunnel.close();
            assertTrue("Peer should receive KIND_CLOSE before socket closes", peerReceivedClose.await(2, TimeUnit.SECONDS));
            clientThread.join(2000);
            serverThread.join(2000);
            assertFalse("Peer thread should not fail", peerFailed.get());
            assertEquals(null, clientError.get());
        }
    }
}
