package com.workstep.android;
import java.io.BufferedReader;
import java.io.InputStreamReader;
public class UdpMultiRunner {
    public static void main(String[] args) throws Exception {
        BufferedReader input=new BufferedReader(new InputStreamReader(System.in));
        try (UdpMultiProbe probe=new UdpMultiProbe(input.readLine())) {
            probe.prepare(new java.net.InetSocketAddress("127.0.0.1",Integer.parseInt(args[0])));
            System.out.println(probe.host+":"+probe.port); System.out.flush();
            String[] target=input.readLine().split(":");
            probe.punch(target[0],Integer.parseInt(target[1]));
            System.out.println("done:"+probe.authenticated+":"+probe.opened+":"+probe.sent+":"+probe.validReceived);
        }
    }
}
