package com.workstep.android;
import java.io.BufferedReader;
import java.io.InputStreamReader;

/** Uses the exact Android socket implementation against a real Python peer. */
public class TcpProbeRunner {
    public static void main(String[] args) throws Exception {
        BufferedReader input = new BufferedReader(new InputStreamReader(System.in));
        try (TcpProbeSocket probe = new TcpProbeSocket(input.readLine())) {
            probe.prepare("127.0.0.1", Integer.parseInt(args[0]));
            System.out.println(probe.mappedHost + ":" + probe.mappedPort);
            String[] peer = input.readLine().split(":");
            System.out.println("done:" + probe.punch(peer[0], Integer.parseInt(peer[1])));
        }
    }
}
