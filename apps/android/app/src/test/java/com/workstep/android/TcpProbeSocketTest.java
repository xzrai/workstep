package com.workstep.android;

import org.junit.Test;
import static org.junit.Assert.*;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.util.concurrent.*;

public class TcpProbeSocketTest {
    @Test public void udpComparisonKeepsOneSocketThroughTheBaselineRetest() throws Exception {
        java.net.InetAddress a = java.net.InetAddress.getByName("127.0.0.1");
        try (java.net.DatagramSocket first = new java.net.DatagramSocket(0,a);
             java.net.DatagramSocket portOnly = new java.net.DatagramSocket(0,a);
             UdpMappingComparison test = new UdpMappingComparison()) {
            ExecutorService worker = Executors.newSingleThreadExecutor();
            try {
                Future<int[]> sources = worker.submit(() -> {
                    int[] ports = new int[4];
                    java.net.DatagramSocket[] observers = {first,portOnly,first,first};
                    for (int i=0; i<observers.length; i++) {
                        observers[i].setSoTimeout(2500);
                        ports[i]=replyUdp(observers[i],false);
                    }
                    return ports;
                });
                String[] results=test.measure(a.getHostAddress(),a.getHostAddress(),first.getLocalPort(),portOnly.getLocalPort());
                for (int port : sources.get(3,TimeUnit.SECONDS)) assertEquals(test.localPort,port);
                for (String result : results) assertEquals("8.8.8.8:"+test.localPort,result);
            } finally { worker.shutdownNow(); }
        }
    }
    @Test public void mappingPortIsReusedForAuthenticatedDirectConnection() throws Exception {
        ExecutorService worker = Executors.newFixedThreadPool(2);
        try (ServerSocket mapper = new ServerSocket(0); ServerSocket peer = new ServerSocket(0);
             TcpProbeSocket probe = new TcpProbeSocket("00".repeat(32))) {
            Future<?> mapping = worker.submit(() -> {
                try (Socket socket = mapper.accept()) {
                    byte[] request = socket.getInputStream().readNBytes(20);
                    byte[] tx = java.util.Arrays.copyOfRange(request, 8, 20);
                    ByteBuffer response = ByteBuffer.allocate(32).putShort((short)0x101).putShort((short)12).putInt(0x2112A442).put(tx)
                            .putShort((short)0x20).putShort((short)8).put((byte)0).put((byte)1)
                            .putShort((short)(socket.getPort() ^ 0x2112)).putInt(0x7f000001 ^ 0x2112A442);
                    socket.getOutputStream().write(response.array());
                    socket.getInputStream().read();
                } catch (Exception error) { throw new RuntimeException(error); }
            });
            Future<?> accepting = worker.submit(() -> {
                try (Socket socket = peer.accept()) {
                    assertEquals(probe.mappedPort, socket.getPort());
                    confirmPeer(socket, probe);
                } catch (Exception error) { throw new RuntimeException(error); }
            });
            probe.prepare("127.0.0.1", mapper.getLocalPort());
            assertEquals("127.0.0.1", probe.mappedHost);
            assertTrue(probe.punch("127.0.0.1", peer.getLocalPort()) >= 0);
            accepting.get(3, TimeUnit.SECONDS);
            probe.close(); mapping.get(3, TimeUnit.SECONDS);
        } finally { worker.shutdownNow(); }
    }

    private static void confirmPeer(Socket socket, TcpProbeSocket probe) throws Exception {
        socket.setSoTimeout(1500);
        String hello = TcpProbeSocket.line(socket.getInputStream());
        java.util.regex.Matcher match = java.util.regex.Pattern.compile("\"nonce\":\"([0-9a-f]{32})\"").matcher(hello);
        assertTrue(match.find());
        String nonce = match.group(1);
        assertTrue(hello.contains(probe.proof("client:" + nonce)));
        String challenge = "b".repeat(32);
        TcpProbeSocket.send(socket, "{\"nonce\":\"" + challenge + "\",\"proof\":\"" + probe.proof("server:" + nonce + ":" + challenge) + "\"}");
        assertTrue(TcpProbeSocket.line(socket.getInputStream()).contains(probe.proof("finish:" + challenge)));
        TcpProbeSocket.send(socket, "{\"ready\":true}");
        assertEquals("workstep-tcp-ping", TcpProbeSocket.line(socket.getInputStream()));
        TcpProbeSocket.send(socket, "workstep-tcp-pong");
    }

    @Test public void androidAcceptsDesktopDialOnMappedPortBetweenRetries() throws Exception {
        checkDesktopDial(false, true);
    }

    @Test public void androidAuthenticatesDesktopWhenItsNatChangesTheSourcePort() throws Exception {
        checkDesktopDial(true, true);
    }

    @Test public void androidRejectsWrongProofFromRemappedPort() throws Exception {
        checkDesktopDial(true, false);
    }

    private void checkDesktopDial(boolean remapped, boolean validProof) throws Exception {
        ExecutorService worker = Executors.newFixedThreadPool(2);
        java.net.InetAddress ip = java.net.InetAddress.getByName("127.0.0.1");
        try (ServerSocket mapper = new ServerSocket(0); Socket desktop = new Socket();
             TcpProbeSocket probe = new TcpProbeSocket("00".repeat(32))) {
            Future<?> mapping = worker.submit(() -> replyMapping(mapper, 0));
            probe.prepare("127.0.0.1", mapper.getLocalPort());
            if (remapped) desktop.bind(new java.net.InetSocketAddress(ip, 0));
            int advertisedPort;
            try (Socket reserve = new Socket()) {
                reserve.bind(new java.net.InetSocketAddress(ip, 0));
                advertisedPort = reserve.getLocalPort();
            }
            Future<Long> phone = worker.submit(() -> probe.punch("127.0.0.1", advertisedPort));
            long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(4);
            while (!"listening_peer".equals(probe.stage) && System.nanoTime() < until)
                Thread.sleep(5);
            assertEquals("listening_peer", probe.stage);
            if (!remapped) desktop.bind(new java.net.InetSocketAddress(ip, advertisedPort));
            desktop.connect(new java.net.InetSocketAddress(ip, probe.localPort), 500);
            if (validProof) {
                confirmPeer(desktop, probe);
                assertTrue(phone.get(2,TimeUnit.SECONDS) >= 0);
            } else {
                desktop.setSoTimeout(1500);
                assertTrue(TcpProbeSocket.line(desktop.getInputStream()).contains("\"nonce\""));
                TcpProbeSocket.send(desktop, "{\"nonce\":\"" + "b".repeat(32) + "\",\"proof\":\"" + "0".repeat(64) + "\"}");
                assertEquals(-1, desktop.getInputStream().read());
                probe.close();
                assertThrows(ExecutionException.class, () -> phone.get(3, TimeUnit.SECONDS));
            }
            assertEquals(validProof, probe.authenticated);
            assertEquals(1, probe.inboundAccepted);
            assertEquals(1, probe.connected);
            probe.close();
            mapping.get(2,TimeUnit.SECONDS);
        } finally {
            worker.shutdownNow();
        }
    }

    @Test public void truncatedMappingResponsePreservesReadStage() throws Exception {
        ExecutorService worker = Executors.newSingleThreadExecutor();
        try (ServerSocket mapper = new ServerSocket(0);
             TcpProbeSocket probe = new TcpProbeSocket("00".repeat(32))) {
            Future<?> serving = worker.submit(() -> {
                try (Socket socket = mapper.accept()) { socket.getInputStream().readNBytes(20); }
                catch (Exception error) { throw new RuntimeException(error); }
            });
            try { probe.prepare("127.0.0.1", mapper.getLocalPort()); fail("truncated response accepted"); }
            catch (java.io.IOException expected) { assertEquals("stun_response", probe.stage); }
            serving.get(3, TimeUnit.SECONDS);
        } finally { worker.shutdownNow(); }
    }

    @Test public void publicMappingParserSkipsPaddedAttributesAndRejectsIpv6() throws Exception {
        byte[] tx = new byte[12];
        byte[] header = ByteBuffer.allocate(20).putShort((short)0x101).putShort((short)20).putInt(0x2112A442).put(tx).array();
        byte[] body = ByteBuffer.allocate(20).putShort((short)0x8022).putShort((short)3).put(new byte[]{97,98,99,0})
                .putShort((short)0x20).putShort((short)8).put((byte)0).put((byte)1)
                .putShort((short)(4567 ^ 0x2112)).putInt(0x08080808 ^ 0x2112A442).array();
        java.net.InetSocketAddress mapped = TcpProbeSocket.parseMapping(header, body, tx);
        assertEquals("8.8.8.8", mapped.getAddress().getHostAddress());
        assertEquals(4567, mapped.getPort());
        body[13] = 2;
        try { TcpProbeSocket.parseMapping(header, body, tx); fail("IPv6 accepted as IPv4"); }
        catch (TcpProbeSocket.MappingIPv4RequiredException expected) { }
        assertTrue(TcpProbeSocket.allowedServer("stun.nextcloud.com",443,"gateway.example"));
        assertFalse(TcpProbeSocket.allowedServer("evil.example",443,"gateway.example"));
        assertFalse(TcpProbeSocket.allowedServer("stun.nextcloud.com",22,"gateway.example"));
    }

    @Test public void twoTcpObserversUseExactlyTheSameLocalPort() throws Exception {
        for (int changed : new int[]{0,1}) {
            ExecutorService worker = Executors.newFixedThreadPool(2);
            try (ServerSocket first = new ServerSocket(0); ServerSocket second = new ServerSocket(0);
                 TcpProbeSocket probe = new TcpProbeSocket("00".repeat(32))) {
                Future<Integer> one = worker.submit(() -> replyMapping(first,0));
                Future<Integer> two = worker.submit(() -> replyMapping(second,changed));
                probe.prepare("127.0.0.1",first.getLocalPort());
                probe.compareMapping("127.0.0.1",second.getLocalPort());
                assertEquals(probe.localPort,probe.comparisonLocalPort);
                assertEquals(changed == 0 ? "same" : "changed",probe.tcpMappingStatus());
                probe.close();
                assertEquals(one.get(3,TimeUnit.SECONDS),two.get(3,TimeUnit.SECONDS));
            } finally { worker.shutdownNow(); }
        }
    }

    private static int replyMapping(ServerSocket server, int changed) throws Exception {
        try (Socket socket = server.accept()) {
            byte[] request=socket.getInputStream().readNBytes(20);
            ByteBuffer response=ByteBuffer.allocate(32).putShort((short)0x101).putShort((short)12).putInt(0x2112A442)
                    .put(java.util.Arrays.copyOfRange(request,8,20)).putShort((short)0x20).putShort((short)8)
                    .put((byte)0).put((byte)1).putShort((short)((socket.getPort()+changed)^0x2112)).putInt(0x08080808^0x2112A442);
            socket.getOutputStream().write(response.array());
            socket.getInputStream().read();return socket.getPort();
        }
    }

    @Test public void udpObserversReuseOneDatagramSocketAndIgnoreWrongNonce() throws Exception {
        ExecutorService worker=Executors.newFixedThreadPool(2);
        try (java.net.DatagramSocket first=new java.net.DatagramSocket(0);
             java.net.DatagramSocket second=new java.net.DatagramSocket(0);
             java.net.DatagramSocket client=new java.net.DatagramSocket(0)) {
            Future<Integer> a=worker.submit(() -> replyUdp(first,true));
            Future<Integer> b=worker.submit(() -> replyUdp(second,false));
            java.net.InetSocketAddress one=TcpProbeSocket.observeUdp(client,"127.0.0.1",first.getLocalPort());
            java.net.InetSocketAddress two=TcpProbeSocket.observeUdp(client,"127.0.0.1",second.getLocalPort());
            assertEquals(client.getLocalPort(),one.getPort());
            assertEquals(one,two);
            assertEquals(a.get(3,TimeUnit.SECONDS),b.get(3,TimeUnit.SECONDS));
        } finally { worker.shutdownNow(); }
    }

    private static int replyUdp(java.net.DatagramSocket server, boolean wrongNonce) throws Exception {
        java.net.DatagramPacket request=new java.net.DatagramPacket(new byte[20],20);server.receive(request);
        if (wrongNonce) server.receive(request); // Exercise a lost initial request and UDP retry.
        byte[] response=ByteBuffer.allocate(32).putShort((short)0x101).putShort((short)12).putInt(0x2112A442)
                .put(java.util.Arrays.copyOfRange(request.getData(),8,20)).putShort((short)0x20).putShort((short)8)
                .put((byte)0).put((byte)1).putShort((short)(request.getPort()^0x2112)).putInt(0x08080808^0x2112A442).array();
        if (wrongNonce) {
            byte[] invalid=response.clone(); invalid[8]^=1;
            server.send(new java.net.DatagramPacket(invalid,32,request.getSocketAddress()));
        }
        server.send(new java.net.DatagramPacket(response,32,request.getSocketAddress()));return request.getPort();
    }

    @Test public void missingObserverIsNotClassifiedAsChangedMapping() throws Exception {
        try (TcpProbeSocket probe = new TcpProbeSocket("00".repeat(32))) {
            assertEquals("unavailable",probe.tcpMappingStatus());
            assertEquals("unavailable",probe.udpMappingStatus());
        }
    }

    @Test public void cancellationPreventsOpeningAnotherSocket() throws Exception {
        TcpProbeSocket probe = new TcpProbeSocket("00".repeat(32)); probe.close();
        try { probe.prepare("127.0.0.1", 3478); fail("cancelled probe opened a socket"); }
        catch (java.io.IOException expected) { assertEquals("Cancelled", expected.getMessage()); }
    }
}
