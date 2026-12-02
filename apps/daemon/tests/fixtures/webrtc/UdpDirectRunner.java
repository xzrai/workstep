package com.workstep.android;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

public final class UdpDirectRunner {
    private static String toHex(byte[] data, int maxLen) {
        int n = Math.min(data.length, maxLen);
        StringBuilder sb = new StringBuilder(n * 2);
        for (int i = 0; i < n; i++) sb.append(String.format("%02x", data[i] & 0xFF));
        return sb.toString();
    }

    private static byte[] fromHex(String hex) {
        byte[] out = new byte[hex.length() / 2];
        for (int i = 0; i < out.length; i++) {
            out[i] = (byte) Integer.parseInt(hex.substring(i * 2, i * 2 + 2), 16);
        }
        return out;
    }

    public static void main(String[] args) throws Exception {
        String secretHex = args[0];
        int observerPort = Integer.parseInt(args[1]);
        int remotePort = Integer.parseInt(args[2]);

        try (UdpDirectTunnel tunnel = new UdpDirectTunnel(secretHex)) {
            tunnel.prepare(new InetSocketAddress("127.0.0.1", observerPort));
            System.out.println("READY:" + tunnel.host + ":" + tunnel.port);
            System.out.flush();

            CountDownLatch opened = new CountDownLatch(1);
            Thread io = new Thread(() -> {
                try {
                    tunnel.connectAndRun("127.0.0.1", remotePort, new UdpDirectTunnel.Listener() {
                        @Override
                        public void onOpen(String peer, long rttMs) {
                            System.out.println("OPEN:" + peer + ":" + rttMs);
                            System.out.flush();
                            opened.countDown();
                        }

                        @Override
                        public void onText(String text) {
                            System.out.println("RXT:" + text);
                            System.out.flush();
                        }

                        @Override
                        public void onBytes(byte[] data) {
                            System.out.println("RXB:" + data.length + ":" + toHex(data, 16));
                            System.out.flush();
                        }

                        @Override
                        public void onClosed(String reason) {
                            System.out.println("CLOSED:" + reason);
                            System.out.flush();
                        }
                    });
                } catch (Exception error) {
                    System.out.println("ERROR:" + error.getClass().getSimpleName() + ":" + error.getMessage());
                    System.out.flush();
                    opened.countDown();
                }
            }, "udp-direct-runner");
            io.setDaemon(true);
            io.start();

            if (!opened.await(15, TimeUnit.SECONDS)) {
                System.out.println("ERROR:Timeout");
                System.out.flush();
                return;
            }

            BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
            String line;
            while ((line = in.readLine()) != null) {
                if (line.equals("CLOSE")) {
                    tunnel.close();
                    break;
                } else if (line.startsWith("T:")) {
                    tunnel.sendText(line.substring(2));
                } else if (line.startsWith("B:")) {
                    tunnel.sendBytes(fromHex(line.substring(2)));
                }
            }
            io.join(3000);
        }
    }
}
