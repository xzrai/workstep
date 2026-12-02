import Foundation

final class DirectUDP {
    let pool = DirectSocketPool()
    let key: Data
    private var sockets: [Int32] = []
    private let sendLock = NSLock()
    private var outbound: [(Data, Bool)] = []
    private var queuedBytes = 0
    private(set) var host = "", port = 0, candidates: [Int] = []
    var stats: [String: Any] = ["stage": "mapping", "opened": 0, "sent": 0, "received": 0, "validReceived": 0, "authenticated": false, "peer": ""]
    init(secret: String) throws { key = try Data(hex: secret) }
    func cancel() { pool.cancel() }
    func close() { pool.closeAll() }
    func enqueue(_ data: Data, binary: Bool) throws {
        try pool.check(); sendLock.lock(); defer { sendLock.unlock() }
        guard data.count <= 16 * 1024 * 1024, queuedBytes + data.count <= 32 * 1024 * 1024, outbound.count < 2048 else { throw DirectError.invalid }
        outbound.append((data, binary)); queuedBytes += data.count
    }
    private func drain() -> [(Data, Bool)] {
        sendLock.lock(); defer { sendLock.unlock() }
        let result = outbound; outbound.removeAll(); queuedBytes = 0; return result
    }
    private func open() throws -> Int32 {
        let fd = try pool.socket(udp: true); sockets.append(fd); stats["opened"] = sockets.count; return fd
    }
    func prepare(observers: [DirectEndpoint]? = nil) throws {
        let targets = try observers ?? [DirectEndpoint.resolve("stun.nextcloud.com", 443), DirectEndpoint.resolve("stun.cloudflare.com", 3478)]
        var lastError: Error = DirectError.timeout
        for i in 0..<2 {
            let fd = try open()
            for target in targets {
                do {
                    let mapped = try DirectSTUN.observe(pool, fd: fd, target: target, udp: true)
                    if candidates.isEmpty { host = mapped.host; port = mapped.port }
                    if mapped.host == host && !candidates.contains(mapped.port) { candidates.append(mapped.port) }
                } catch { try pool.check(); lastError = error }
            }
            if i == 0 && candidates.isEmpty { throw lastError }
        }
        stats["stage"] = "ready"
    }
    private func frame(_ version: String, _ kind: UInt8, _ nonce: Data) -> Data {
        let body = Data(version.utf8) + Data([kind]) + nonce; return body + directHMAC(key, body)
    }
    private func valid(_ packet: Data, version: String, size: Int = 53) -> Bool {
        packet.count == size && packet.prefix(4) == Data(version.utf8) && directVerify(key, packet.subdata(in: 0..<size - 32), packet.suffix(32))
    }
    private func increment(_ key: String) { stats[key] = (stats[key] as? Int ?? 0) + 1 }
    private func send(_ fd: Int32, _ data: Data, _ target: DirectEndpoint) throws { try pool.send(fd, data, to: target); increment("sent") }
    private func winner(target: DirectEndpoint, nonce: Data, business: Bool) throws -> (Int32, Data) {
        try target.validatePeer(mappedHost: host)
        let version = business ? "WSU2" : "WSU1", hello = frame(business ? "WSU2" : "WSU1", 67, nonce)
        let deadline = DirectClock.now + (business ? 36 : 38)
        var nextSend: TimeInterval = 0, cursor = 0
        stats["stage"] = "probing"
        for fd in sockets { try send(fd, hello, target) }
        while DirectClock.now < deadline {
            try pool.check()
            if DirectClock.now >= nextSend {
                if sockets.count < 256 { do { _ = try open() } catch { if sockets.count < 2 { throw error } } }
                try send(sockets[cursor % sockets.count], hello, target); cursor += 1; nextSend = DirectClock.now + 0.008
            }
            for fd in sockets {
                // Limit reads per socket to keep deadlines and cancellation responsive.
                for _ in 0..<8 {
                    guard let (packet, source) = try pool.receive(fd) else { break }; increment("received")
                    guard source == target else { continue }
                    if valid(packet, version: version), packet[4] == 80 { increment("validReceived"); try send(fd, hello, target) }
                    if valid(packet, version: version, size: business ? 69 : 53), packet[4] == 83, packet.subdata(in: 5..<21) == nonce {
                        increment("validReceived"); stats["peer"] = target.description
                        return (fd, business ? packet.subdata(in: 21..<37) : Data())
                    }
                }
            }
            usleep(5000)
        }
        throw DirectError.timeout
    }
    func probe(_ target: DirectEndpoint) throws -> Double {
        let nonce = Data.random(16), (fd, _) = try winner(target: target, nonce: nonce, business: false)
        let ack = frame("WSU1", 65, nonce), finish = frame("WSU1", 70, nonce), started = DirectClock.now
        let deadline = started + 8
        var nextSend: TimeInterval = 0, done: TimeInterval?
        stats["stage"] = "verifying"
        while DirectClock.now < deadline {
            try pool.check()
            if DirectClock.now >= nextSend { try send(fd, done == nil ? ack : finish, target); nextSend = DirectClock.now + 0.1 }
            if let (packet, source) = try pool.receive(fd) {
                increment("received")
                if source == target && valid(packet, version: "WSU1") && packet.subdata(in: 5..<21) == nonce {
                    increment("validReceived")
                    if packet[4] == 68 { if done == nil { done = DirectClock.now }; try send(fd, finish, target) }
                    else if packet[4] == 83 { try send(fd, ack, target) }
                }
            }
            if let done, DirectClock.now - done >= 1 { stats["authenticated"] = true; stats["stage"] = "complete"; return (done - started) * 1000 }
            usleep(5000)
        }
        throw DirectError.timeout
    }
    func run(_ target: DirectEndpoint, onOpen: (Double) -> Void, onData: @escaping (Data, Bool) -> Void) throws {
        let nonce = Data.random(16), (fd, serverNonce) = try winner(target: target, nonce: nonce, business: true)
        for other in sockets where other != fd { pool.close(other) }; sockets = [fd]
        var buffer: Int32 = 512 * 1024
        setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &buffer, 4); setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &buffer, 4)
        let channel = DirectReliableChannel(master: key, client: nonce, server: serverNonce, emit: { [pool] in try pool.send(fd, $0, to: target) }, deliver: onData)
        let started = DirectClock.now
        var lastRx = started, lastPing = started, opened = false
        try channel.send(0x30)
        defer { try? channel.send(0x40) }
        while !channel.closed {
            try pool.check()
            if channel.canEnqueue { for (data, binary) in drain() { try channel.enqueue(data, binary: binary) } }
            for _ in 0..<128 {
                guard let (packet, source) = try pool.receive(fd) else { break }
                guard source == target else { continue }
                if try channel.receive(packet) {
                    lastRx = DirectClock.now
                    if !opened { opened = true; onOpen((lastRx - started) * 1000) }
                } else if !opened && valid(packet, version: "WSU2", size: 69) { try channel.send(0x30) }
            }
            if !opened && DirectClock.now - started > 10 { throw DirectError.timeout }
            if DirectClock.now - lastRx > 35 { throw DirectError.timeout }
            try channel.tick()
            if DirectClock.now - lastPing >= (opened ? 10 : 0.2) { try channel.send(0x30); lastPing = DirectClock.now }
            usleep(5000)
        }
    }
}
