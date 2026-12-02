import Foundation
import Darwin

final class DirectTCPProbe {
    let pool = DirectSocketPool()
    let key: Data
    var stats: [String: Any] = ["stage": "prepare", "attempts": 0, "connected": 0, "authenticated": false,
        "listenWindows": 0, "inboundAccepted": 0, "mapping_check_version": 1,
        "listen_error_type": "", "last_error_type": "", "error_counts": [String: Int]()]
    private var localPort = 0
    private var mappedHost = ""
    init(secret: String) throws { key = try Data(hex: secret) }
    func cancel() { pool.cancel() }
    func close() { pool.closeAll() }
    private func count(_ field: String) { stats[field] = (stats[field] as? Int ?? 0) + 1 }
    private func observeTCP(_ host: String, _ port: Int, reuse: Int = 0) throws -> (DirectEndpoint, Int) {
        stats["stage"] = "resolving"
        let target = try DirectEndpoint.resolve(host, port), fd = try pool.socket(udp: false, port: reuse)
        let bound = try pool.localPort(fd)
        if reuse == 0 { localPort = bound; stats["local_port"] = bound }
        else { stats["comparison_local_port"] = bound }
        stats["stage"] = "connecting"
        try pool.connect(fd, target, until: DirectClock.now + 3.5)
        stats["stage"] = "stun_response"
        let mapped = try DirectSTUN.observe(pool, fd: fd, target: target, udp: false)
        return (mapped, bound) // Keep the observer socket until the test closes.
    }
    func prepare(host: String = "stun.nextcloud.com", port: Int = 443) throws {
        let (mapped, local) = try observeTCP(host, port)
        localPort = local; mappedHost = mapped.host
        stats["host"] = mapped.host; stats["port"] = mapped.port; stats["local_port"] = local
    }
    func checkMappings() throws {
        do { try prepare() } catch { stats["mapping_error"] = directErrorName(error) }
        try pool.check()
        if !mappedHost.isEmpty {
            do {
                let (second, local) = try observeTCP("turn.cloudflare.com", 3478, reuse: localPort)
                stats["comparison_host"] = second.host; stats["comparison_port"] = second.port; stats["comparison_local_port"] = local
            } catch { stats["comparison_error"] = directErrorName(error) }
        }
        let fd = try pool.socket(udp: true); stats["udp_local_port"] = try pool.localPort(fd)
        for (hostname, port, prefix, errorKey) in [("stun.nextcloud.com", 443, "udp_", "udp_error"), ("stun.cloudflare.com", 3478, "udp_second_", "udp_second_error")] {
            do {
                let mapped = try DirectSTUN.observe(pool, fd: fd, target: DirectEndpoint.resolve(hostname, port), udp: true)
                stats[prefix + "host"] = mapped.host; stats[prefix + "port"] = mapped.port
            } catch { stats[errorKey] = directErrorName(error); try pool.check() }
        }
        stats["tcp_mapping_status"] = mappingStatus("", "comparison_")
        stats["udp_mapping_status"] = mappingStatus("udp_", "udp_second_")
        stats["stage"] = "mapping_complete"
    }
    private func mappingStatus(_ a: String, _ b: String) -> String {
        guard let first = stats[a + "host"] as? String, let second = stats[b + "host"] as? String,
              let p1 = stats[a + "port"] as? Int, let p2 = stats[b + "port"] as? Int else { return "unavailable" }
        return first == second && p1 == p2 ? "same" : "changed"
    }
    private func recordPeerError(_ error: Error) throws {
        try pool.check()
        let name = directErrorName(error)
        stats["last_error_type"] = name
        var counts = stats["error_counts"] as? [String: Int] ?? [:]
        counts[name, default: 0] += 1
        stats["error_counts"] = counts
    }
    func punch(_ target: DirectEndpoint) throws -> Double {
        try target.validatePeer(mappedHost: mappedHost)
        guard localPort > 0, !mappedHost.isEmpty else { throw DirectError.invalid }
        let deadline = DirectClock.now + 15
        var pause = 0.15
        while DirectClock.now < deadline {
            try pool.check(); count("attempts")
            do {
                stats["stage"] = "binding"
                let fd = try pool.socket(udp: false, port: localPort)
                defer { pool.close(fd) }
                stats["stage"] = "connecting_peer"
                try pool.connect(fd, target, until: deadline)
                return try verify(fd)
            } catch { try recordPeerError(error) }
            let retryAt = min(deadline, DirectClock.now + pause)
            if DirectClock.now < retryAt {
                do {
                    let listener = try pool.socket(udp: false, port: localPort)
                    defer { pool.close(listener) }
                    guard listen(listener, 4) == 0 else { throw DirectError.system(errno) }
                    count("listenWindows"); stats["stage"] = "listening_peer"
                    do {
                        let incoming = try pool.accept(listener, host: target.host, until: retryAt)
                        defer { pool.close(incoming) }; count("inboundAccepted")
                        return try verify(incoming)
                    } catch { try recordPeerError(error) }
                } catch {
                    try pool.check()
                    stats["listen_error_type"] = directErrorName(error)
                }
                while DirectClock.now < retryAt { try pool.check(); usleep(10000) }
            }
            pause = min(2, pause * 1.5)
        }
        throw DirectError.timeout
    }
    private func verify(_ fd: Int32) throws -> Double {
        count("connected"); stats["stage"] = "peer_verification"
        let nonce = Data.random(16).hex
        func proof(_ value: String) -> String { directHMAC(key, Data(value.utf8)).hex }
        func send(_ value: String) throws { try pool.write(fd, Data((value + "\n").utf8), until: DirectClock.now + 1.5) }
        try send("{\"nonce\":\"\(nonce)\",\"proof\":\"\(proof("client:" + nonce))\"}")
        let line = try pool.line(fd, until: DirectClock.now + 1.5)
        guard let response = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any],
              let serverNonce = response["nonce"] as? String, serverNonce.count == 32, serverNonce.allSatisfy({ "0123456789abcdef".contains($0) }),
              let tag = response["proof"] as? String, let auth = try? Data(hex: tag),
              directVerify(key, Data("server:\(nonce):\(serverNonce)".utf8), auth) else { throw DirectError.invalid }
        try send("{\"proof\":\"\(proof("finish:" + serverNonce))\"}")
        let ready = try pool.line(fd, until: DirectClock.now + 1.5)
        guard let confirmed = try JSONSerialization.jsonObject(with: Data(ready.utf8)) as? [String: Any], confirmed["ready"] as? Bool == true else { throw DirectError.invalid }
        stats["stage"] = "ping"
        let start = DirectClock.now; try send("workstep-tcp-ping")
        guard try pool.line(fd, until: DirectClock.now + 1.5) == "workstep-tcp-pong" else { throw DirectError.invalid }
        stats["stage"] = "complete"; stats["authenticated"] = true
        return (DirectClock.now - start) * 1000
    }
}
func directErrorName(_ error: Error) -> String {
    guard let error = error as? DirectError else { return "IOException" }
    switch error {
    case .cancelled: return "CancelledException"
    case .timeout: return "SocketTimeoutException"
    case .invalid: return "ProtocolException"
    case .ipv4Required: return "MappingIPv4RequiredException"
    case .closed: return "EOFException"
    case .system: return "SocketException"
    }
}
