import XCTest
import Foundation
import Darwin
import CryptoKit

// Compiles the production transport into the iOS test runner. All endpoints are
// ephemeral loopback sockets; no gateway, public STUN or user configuration.
final class NativeDirectTransportTests: XCTestCase {
    private let secret = String(repeating: "11", count: 32)

    func testUDPMultiPortAuthenticationOnIOS() throws {
        let server = try DatagramFixture(business: false)
        defer { server.stop() }
        let client = try DirectUDP(secret: secret)
        defer { client.close() }
        try client.prepare(observers: [server.endpoint])
        XCTAssertEqual(client.host, "127.0.0.1")
        XCTAssertEqual(client.candidates.count, 2)
        XCTAssertGreaterThanOrEqual(try client.probe(server.endpoint), 0)
        XCTAssertEqual(client.stats["authenticated"] as? Bool, true)
    }

    func testEncryptedUDPTextAnd64KiBOnIOS() throws {
        let server = try DatagramFixture(business: true)
        defer { server.stop() }
        let client = try DirectUDP(secret: secret)
        defer { client.close() }
        try client.prepare(observers: [server.endpoint])
        let payload = Data((0..<65536).map { UInt8($0 % 251) })
        var delivered = 0
        DispatchQueue.global().asyncAfter(deadline: .now() + 8) { client.cancel() }
        do {
            try client.run(server.endpoint, onOpen: { _ in
                do { try client.enqueue(Data("ios-native".utf8), binary: false); try client.enqueue(payload, binary: true) }
                catch { XCTFail("Could not enqueue payload: \(error)"); client.cancel() }
            }, onData: { data, binary in
                if binary { XCTAssertEqual(data, payload) }
                else { XCTAssertEqual(String(decoding: data, as: UTF8.self), "ios-native") }
                delivered += 1
                if delivered == 2 { client.cancel() }
            })
        } catch DirectError.cancelled { }
        XCTAssertEqual(delivered, 2)
    }

    func testUDPPunchCancellationOnIOS() throws {
        let server = try DatagramFixture(business: false, respond: false)
        defer { server.stop() }
        let client = try DirectUDP(secret: secret)
        defer { client.close() }
        try client.prepare(observers: [server.endpoint])
        let started = DirectClock.now
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.1) { client.cancel() }
        XCTAssertThrowsError(try client.probe(server.endpoint)) { error in
            guard case DirectError.cancelled = error else { XCTFail("Unexpected error: \(error)"); return }
        }
        XCTAssertLessThan(DirectClock.now - started, 1)
    }

    func testUDPObserverDelayedReplyMatchesAndroidBudget() throws {
        let observer = try DatagramFixture(business: false, observerDelay: 2.2)
        defer { observer.stop() }
        let client = try DirectUDP(secret: secret)
        defer { client.close() }
        try client.prepare(observers: [observer.endpoint])
        XCTAssertEqual(client.candidates.count, 2)
    }

    func testIPv6MappingErrorAndLocalPortMatchAndroid() throws {
        let observer = try TCPFixture(observer: true, ipv6Mapping: true)
        defer { observer.stop() }
        let client = try DirectTCPProbe(secret: secret)
        defer { client.close() }
        XCTAssertThrowsError(try client.prepare(host: "127.0.0.1", port: observer.endpoint.port)) { error in
            XCTAssertEqual(directErrorName(error), "MappingIPv4RequiredException")
        }
        XCTAssertGreaterThan(client.stats["local_port"] as? Int ?? 0, 0)
    }

    func testTCPSamePortAndPeerVerificationOnIOS() throws {
        let observer = try TCPFixture(observer: true), server = try TCPFixture(observer: false)
        defer { observer.stop(); server.stop() }
        let client = try DirectTCPProbe(secret: secret)
        defer { client.close() }
        try client.prepare(host: "127.0.0.1", port: observer.endpoint.port)
        XCTAssertEqual(client.stats["port"] as? Int, client.stats["local_port"] as? Int)
        XCTAssertGreaterThanOrEqual(try client.punch(server.endpoint), 0)
        XCTAssertEqual(client.stats["authenticated"] as? Bool, true)
    }
}

private func bindingResponse(_ request: Data, _ endpoint: DirectEndpoint) -> Data {
    var result = Data([1,1,0,12,0x21,0x12,0xa4,0x42])
    result.append(request.subdata(in: 8..<20))
    result.append(contentsOf: [0,0x20,0,8,0,1]); result.put(UInt64(endpoint.port) ^ 0x2112, 2)
    let address = endpoint.host.split(separator: ".").reduce(UInt64(0)) { ($0 << 8) | UInt64($1)! }
    result.put(address ^ 0x2112a442, 4)
    return result
}

private final class DatagramFixture {
    let pool = DirectSocketPool()
    let endpoint: DirectEndpoint
    private let group = DispatchGroup()
    init(business: Bool, respond: Bool = true, observerDelay: TimeInterval = 0) throws {
        let fd = try pool.socket(udp: true)
        endpoint = try DirectEndpoint("127.0.0.1", pool.localPort(fd))
        let pool = self.pool
        group.enter()
        DispatchQueue.global(qos: .userInitiated).async { [group] in
            defer { pool.closeAll(); group.leave() }
            let key = Data(repeating: 0x11, count: 32), serverNonce = Data(repeating: 0x73, count: 16)
            var clientNonce = Data(), selected: DirectEndpoint?, packetSeq: UInt64 = 0, messageSeq: UInt64 = 0
            var incoming = Data()
            var pendingBindings: [(TimeInterval, Data, DirectEndpoint)] = []
            func emit(_ kind: UInt8, message: UInt64, ack: UInt64, payload: Data, to target: DirectEndpoint) throws {
                packetSeq += 1
                var header = Data("WSD2".utf8) + Data([kind, 0]); header.put(packetSeq, 8); header.put(message, 4); header.put(ack, 4); header.put(0, 4)
                var nonce = Data("WSD2".utf8); nonce.put(packetSeq, 8)
                let sendKey = SymmetricKey(data: directHMAC(key, Data("s2c".utf8) + clientNonce + serverNonce))
                let box = try AES.GCM.seal(payload, using: sendKey, nonce: AES.GCM.Nonce(data: nonce), authenticating: header)
                try pool.send(fd, header + box.ciphertext + box.tag, to: target)
            }
            while !pool.cancelled {
                do {
                    while let first = pendingBindings.first, first.0 <= DirectClock.now {
                        pendingBindings.removeFirst()
                        try pool.send(fd, first.1, to: first.2)
                    }
                    guard let (data, source) = try pool.receive(fd) else { usleep(2000); continue }
                    if data.count == 20 && data.number(0, 2) == 1 {
                        pendingBindings.append((DirectClock.now + observerDelay, bindingResponse(data, source), source)); continue
                    }
                    guard respond else { continue }
                    let version = Data((business ? "WSU2" : "WSU1").utf8)
                    if data.count == 53 && data.prefix(4) == version && directVerify(key, data.subdata(in: 0..<21), data.suffix(32)) {
                        var response = version
                        if data[4] == 67 {
                            if selected == nil { selected = source; clientNonce = data.subdata(in: 5..<21) }
                            guard !business || source == selected else { continue }
                            response.append(83); response.append(data.subdata(in: 5..<21))
                            if business { response.append(serverNonce) }
                        } else if data[4] == 65 { response.append(68); response.append(data.subdata(in: 5..<21)) }
                        else { continue }
                        try pool.send(fd, response + directHMAC(key, response), to: source)
                    } else if business && source == selected && data.count >= 42 && data.prefix(4) == Data("WSD2".utf8) {
                        let recvKey = SymmetricKey(data: directHMAC(key, Data("c2s".utf8) + clientNonce + serverNonce))
                        var nonce = Data("WSD2".utf8); nonce.put(data.number(6, 8), 8)
                        let box = try AES.GCM.SealedBox(nonce: AES.GCM.Nonce(data: nonce), ciphertext: data.subdata(in: 26..<data.count - 16), tag: data.suffix(16))
                        let payload = try AES.GCM.open(box, using: recvKey, authenticating: data.prefix(26))
                        if data[4] == 0x30 { try emit(0x31, message: 0, ack: data.number(14, 4), payload: Data(), to: source) }
                        if [0x10, 0x11, 0x12, 0x13].contains(data[4]) {
                            incoming.append(payload)
                            try emit(0x20, message: 0, ack: data.number(14, 4), payload: Data(), to: source)
                            if data[4] == 0x11 || data[4] == 0x13 {
                                let binary = data[4] == 0x13, chunks = max(1, (incoming.count + 1099) / 1100)
                                for index in 0..<chunks {
                                    messageSeq += 1
                                    let kind: UInt8 = binary ? (index == chunks - 1 ? 0x13 : 0x12) : (index == chunks - 1 ? 0x11 : 0x10)
                                    try emit(kind, message: messageSeq, ack: data.number(14, 4), payload: incoming.subdata(in: min(index * 1100, incoming.count)..<min((index + 1) * 1100, incoming.count)), to: source)
                                }
                                incoming.removeAll()
                            }
                        }
                    }
                } catch { if !pool.cancelled { XCTFail("UDP fixture failed: \(error)") }; return }
            }
        }
    }
    func stop() { pool.cancel(); _ = group.wait(timeout: .now() + 2) }
}

private final class TCPFixture {
    let pool = DirectSocketPool()
    let endpoint: DirectEndpoint
    private let group = DispatchGroup()
    init(observer: Bool, ipv6Mapping: Bool = false) throws {
        let fd = try pool.socket(udp: false)
        guard listen(fd, 4) == 0 else { throw DirectError.system(errno) }
        endpoint = try DirectEndpoint("127.0.0.1", pool.localPort(fd))
        let pool = self.pool
        group.enter()
        DispatchQueue.global(qos: .userInitiated).async { [group] in
            defer { pool.closeAll(); group.leave() }
            do {
                let peer = try pool.accept(fd, host: "127.0.0.1", until: DirectClock.now + 8)
                let until = DirectClock.now + 5
                if observer {
                    let request = try pool.read(peer, count: 20, until: until)
                    // Recover the true source port rather than assuming a fixture port.
                    var address = sockaddr_in(), size = socklen_t(MemoryLayout<sockaddr_in>.size)
                    _ = withUnsafeMutablePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { getpeername(peer, $0, &size) } }
                    var response = bindingResponse(request, DirectEndpoint(address))
                    if ipv6Mapping {
                        response = Data([1,1,0,24,0x21,0x12,0xa4,0x42]) + request.subdata(in: 8..<20)
                        response.append(contentsOf: [0,0x20,0,20,0,2,0x12,0x34])
                        response.append(Data(repeating: 0, count: 16))
                    }
                    try pool.write(peer, response, until: until)
                    while !pool.cancelled { usleep(2000) }
                } else {
                    let request = try JSONSerialization.jsonObject(with: Data(pool.line(peer, until: until).utf8)) as! [String: String]
                    let key = Data(repeating: 0x11, count: 32), nonce = request["nonce"]!, serverNonce = String(repeating: "ab", count: 16)
                    XCTAssertEqual(request["proof"], directHMAC(key, Data(("client:" + nonce).utf8)).hex)
                    let proof = directHMAC(key, Data("server:\(nonce):\(serverNonce)".utf8)).hex
                    try pool.write(peer, Data("{\"nonce\":\"\(serverNonce)\",\"proof\":\"\(proof)\"}\n".utf8), until: until)
                    let finish = try JSONSerialization.jsonObject(with: Data(pool.line(peer, until: until).utf8)) as! [String: String]
                    XCTAssertEqual(finish["proof"], directHMAC(key, Data(("finish:" + serverNonce).utf8)).hex)
                    try pool.write(peer, Data("{\"ready\":true}\n".utf8), until: until)
                    XCTAssertEqual(try pool.line(peer, until: until), "workstep-tcp-ping")
                    try pool.write(peer, Data("workstep-tcp-pong\n".utf8), until: until)
                }
            } catch { if !pool.cancelled { XCTFail("TCP fixture failed: \(error)") } }
        }
    }
    func stop() { pool.cancel(); _ = group.wait(timeout: .now() + 2) }
}
