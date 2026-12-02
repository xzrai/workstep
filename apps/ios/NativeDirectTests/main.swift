import Foundation

func output(_ value: [String: Any]) {
    let data = try! JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
    print(String(decoding: data, as: UTF8.self)); fflush(stdout)
}
let args = CommandLine.arguments
let mode = args[1], key = String(repeating: "11", count: 32)
do {
    if mode == "stun" {
        let nonce = Data(repeating: 1, count: 12)
        let request = DirectSTUN.request(nonce)
        assert(request.count == 20 && request.number(4, 4) == 0x2112a442)
        assert((try? DirectSTUN.parse(request, nonce: nonce)) == nil)
        let pool = DirectSocketPool(); let fd = try pool.socket(udp: true)
        let bound = try pool.localPort(fd); assert(bound > 0)
        pool.cancel(); assert((try? pool.socket(udp: true)) == nil); pool.closeAll()
        assert((try? DirectEndpoint("127.0.0.1", 5).validatePeer(mappedHost: "8.8.8.8")) == nil)
        output(["ok": true])
    } else if mode == "tcp" {
        let test = try DirectTCPProbe(secret: key); defer { test.close() }
        try test.prepare(host: "127.0.0.1", port: Int(args[2])!)
        output(test.stats)
        let target = readLine()!.split(separator: ":")
        let rtt = try test.punch(DirectEndpoint(String(target[0]), Int(target[1])!))
        output(["ok": true, "rtt": rtt, "authenticated": test.stats["authenticated"]!])
    } else {
        let tunnel = try DirectUDP(secret: key); defer { tunnel.close() }
        try tunnel.prepare(observers: [DirectEndpoint("127.0.0.1", Int(args[2])!)])
        output(["host": tunnel.host, "port": tunnel.port, "candidates": tunnel.candidates])
        let target = readLine()!.split(separator: ":")
        let peer = try DirectEndpoint(String(target[0]), Int(target[1])!)
        if mode == "probe" {
            let rtt = try tunnel.probe(peer); output(["ok": true, "rtt": rtt, "stats": tunnel.stats])
        } else if mode == "cancel" {
            DispatchQueue.global().asyncAfter(deadline: .now() + 0.1) { tunnel.cancel() }
            do { _ = try tunnel.probe(peer); throw DirectError.invalid }
            catch DirectError.cancelled { output(["ok": true]) }
        } else {
            var messages = 0
            try tunnel.run(peer, onOpen: { _ in
                try! tunnel.enqueue(Data("hello-ios".utf8), binary: false)
                try! tunnel.enqueue(Data((0..<65536).map { UInt8($0 % 251) }), binary: true)
            }, onData: { data, binary in
                if binary { assert(data == Data((0..<65536).map { UInt8($0 % 251) })) }
                else { assert(String(decoding: data, as: UTF8.self) == "reply-ios") }
                messages += 1
                if messages == 2 { output(["ok": true, "messages": messages]); tunnel.cancel() }
            })
        }
    }
} catch DirectError.cancelled { exit(0) }
catch { output(["error": directErrorName(error)]); exit(1) }
