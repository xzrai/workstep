import Foundation
import Network

// Main-thread owner. Every session has its own serial worker and a generation-scoped reply.
final class NativeDirectBridge {
    private var generation = ["udpDirect": 0, "directTest": 0]
    private var direct: DirectUDP?, probe: DirectUDP?, tcp: DirectTCPProbe?, comparison: DirectSocketPool?
    private var directQueue = DispatchQueue(label: "workstep.udp-direct", qos: .userInitiated)
    private var testQueue = DispatchQueue(label: "workstep.direct-test", qos: .userInitiated)
    private let pathMonitor = NWPathMonitor()
    private let pathQueue = DispatchQueue(label: "workstep.net-path", qos: .utility)
    private let pathLock = NSLock()
    private var networkTransport = "unknown"
    var reply: ((String, String) -> Void)?

    init() {
        pathMonitor.pathUpdateHandler = { [weak self] path in
            let transport: String
            if path.status != .satisfied { transport = "none" }
            else if path.usesInterfaceType(.wifi) { transport = "wifi" }
            else if path.usesInterfaceType(.wiredEthernet) { transport = "ethernet" }
            else if path.usesInterfaceType(.cellular) { transport = "cellular" }
            else { transport = "other" }
            self?.pathLock.lock()
            self?.networkTransport = transport
            self?.pathLock.unlock()
        }
        pathMonitor.start(queue: pathQueue)
    }

    deinit {
        pathMonitor.cancel()
        direct?.cancel(); probe?.cancel(); tcp?.cancel(); comparison?.cancel()
    }

    private func currentNetworkTransport() -> String {
        pathLock.lock()
        let value = networkTransport
        pathLock.unlock()
        return value
    }
    func cancel(_ kind: String? = nil) {
        if kind == nil || kind == "udpDirect" {
            generation["udpDirect", default: 0] += 1
            let old = direct; direct = nil; old?.cancel()
            directQueue.async { old?.close() }
            directQueue = DispatchQueue(label: "workstep.udp-direct", qos: .userInitiated)
        }
        if kind == nil || kind == "directTest" {
            generation["directTest", default: 0] += 1
            let oldUDP = probe, oldTCP = tcp, oldComparison = comparison
            probe = nil; tcp = nil; comparison = nil
            oldUDP?.cancel(); oldTCP?.cancel(); oldComparison?.cancel()
            testQueue.async { oldUDP?.close(); oldTCP?.close(); oldComparison?.closeAll() }
            testQueue = DispatchQueue(label: "workstep.direct-test", qos: .userInitiated)
        }
    }
    private func post(_ kind: String, generation expected: Int, _ object: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: object), let json = String(data: data, encoding: .utf8) else { return }
        postRaw(kind, generation: expected, kind == "udpDirect" ? "C" + json : json)
    }
    private func postRaw(_ kind: String, generation expected: Int, _ raw: String) {
        DispatchQueue.main.async { [weak self] in
            guard let self, self.generation[kind] == expected else { return }
            self.reply?(kind == "udpDirect" ? "WorkStepUdpDirect" : "WorkStepTcpProbe", raw)
        }
    }
    func handle(_ kind: String, raw: String) {
        guard ["udpDirect", "directTest"].contains(kind), raw.utf8.count <= 24 * 1024 * 1024 else { return }
        let round = generation[kind, default: 0]
        var requestID = -1
        do {
            if kind == "udpDirect", let tag = raw.first, tag == "T" || tag == "B" {
                guard let direct else { throw DirectError.closed }
                let payload: Data
                if tag == "B" { guard let decoded = Data(base64Encoded: String(raw.dropFirst())) else { throw DirectError.invalid }; payload = decoded }
                else { payload = Data(raw.dropFirst().utf8) }
                try direct.enqueue(payload, binary: tag == "B"); return
            }
            guard raw.utf8.count <= 2048, let object = try JSONSerialization.jsonObject(with: Data(raw.utf8)) as? [String: Any] else { throw DirectError.invalid }
            requestID = object["id"] as? Int ?? -1
            if kind == "udpDirect" { try handleDirect(object, round: round) }
            else { try handleTest(object, round: round) }
        } catch {
            cancel(kind)
            post(kind, generation: generation[kind, default: 0], ["id": requestID, "type": "error", "event": "error", "stage": "configuration", "udp_probe_version": 1, "code": "native_direct_error", "error_type": directErrorName(error)])
        }
    }
    private func handleDirect(_ request: [String: Any], round: Int) throws {
        let cmd = request["cmd"] as? String
        if cmd == "network" {
            post("udpDirect", generation: round, ["event": "network", "transport": currentNetworkTransport()])
            return
        }
        if cmd == "close" { cancel("udpDirect"); return }
        if cmd == "prepare" {
            guard let secret = request["secret"] as? String else { throw DirectError.invalid }
            cancel("udpDirect")
            let current = generation["udpDirect", default: 0], session = try DirectUDP(secret: secret)
            direct = session
            directQueue.async { [weak self] in
                do {
                    try session.prepare()
                    self?.post("udpDirect", generation: current, ["event": "prepared", "host": session.host, "port": session.port, "candidatePorts": session.candidates])
                } catch { session.close(); self?.post("udpDirect", generation: current, ["event": "error", "code": "udp_mapping_failed"]) }
            }
        } else if cmd == "connect" {
            guard let session = direct, let host = request["host"] as? String, let port = request["port"] as? Int else { throw DirectError.invalid }
            let target = try DirectEndpoint(host, port)
            directQueue.async { [weak self] in
                defer { session.close() }
                do {
                    try session.run(target, onOpen: { rtt in
                        self?.post("udpDirect", generation: round, ["event": "open", "peer": target.description, "localEndpoint": "\(session.host):\(session.port)", "rttMs": rtt])
                    }, onData: { data, binary in
                        self?.postRaw("udpDirect", generation: round, binary ? "B" + data.base64EncodedString() : "T" + String(decoding: data, as: UTF8.self))
                    })
                    self?.post("udpDirect", generation: round, ["event": "closed", "reason": "peer_closed"])
                } catch { self?.post("udpDirect", generation: round, ["event": "closed", "reason": directErrorName(error)]) }
            }
        } else { throw DirectError.invalid }
    }
    private func handleTest(_ request: [String: Any], round: Int) throws {
        guard let id = request["id"] as? Int, let type = request["type"] as? String else { throw DirectError.invalid }
        if type == "cancel" { cancel("directTest"); return }
        if ["udp_compare", "udp_prepare", "prepare", "mapping_check"].contains(type) {
            guard probe == nil && tcp == nil && comparison == nil else { throw DirectError.invalid }
            // A hard limit also releases prepared sockets if the page never starts punching.
            let lifetime: TimeInterval = type.hasPrefix("udp_") ? 75 : 55
            DispatchQueue.main.asyncAfter(deadline: .now() + lifetime) { [weak self] in
                if self?.generation["directTest"] == round { self?.cancel("directTest") }
            }
        }
        if type == "udp_compare" {
            let pool = DirectSocketPool(); comparison = pool
            testQueue.async { [weak self] in
                defer { pool.closeAll() }
                var result: [String: Any] = ["id": id, "type": type, "udp_probe_version": 1]
                do {
                    let fd = try pool.socket(udp: true); result["local_port"] = try pool.localPort(fd)
                    var observations: [String] = []
                    for (host, port) in [("3.22.142.132", 3478), ("3.22.142.132", 3479), ("3.135.212.85", 3478), ("3.22.142.132", 3478)] {
                        do { observations.append(try DirectSTUN.observe(pool, fd: fd, target: DirectEndpoint(host, port), udp: true).description) }
                        catch { try pool.check(); observations.append(directErrorName(error)) }
                    }
                    result["observations"] = observations
                } catch { result["type"] = "error"; result["error_type"] = directErrorName(error) }
                self?.post("directTest", generation: round, result)
            }
        } else if type == "udp_prepare" || type == "udp_punch" {
            let session: DirectUDP
            if type == "udp_prepare", let secret = request["secret"] as? String { session = try DirectUDP(secret: secret); probe = session }
            else if let probe { session = probe } else { throw DirectError.invalid }
            let target = type == "udp_punch" ? try endpoint(request) : nil
            testQueue.async { [weak self] in
                var result: [String: Any] = ["id": id, "type": type, "udp_probe_version": 1]
                do {
                    if let target { defer { session.close() }; result["rtt_ms"] = try session.probe(target) }
                    else { try session.prepare() }
                } catch { session.close(); result["type"] = "error"; result["error_type"] = directErrorName(error) }
                result.merge(session.stats) { first, _ in first }
                result["host"] = session.host; result["port"] = session.port; result["candidatePorts"] = session.candidates
                self?.post("directTest", generation: round, result)
            }
        } else if ["prepare", "mapping_check", "punch"].contains(type) {
            let session: DirectTCPProbe
            if type != "punch", let secret = request["secret"] as? String { session = try DirectTCPProbe(secret: secret); tcp = session }
            else if let tcp { session = tcp } else { throw DirectError.invalid }
            // Mapping destinations are fixed; page-supplied addresses are only accepted for authenticated peers.
            if type == "prepare" && (request["host"] as? String != "stun.nextcloud.com" || request["port"] as? Int != 443) { throw DirectError.invalid }
            let target = type == "punch" ? try endpoint(request) : nil
            testQueue.async { [weak self] in
                var result: [String: Any] = ["id": id, "type": type == "mapping_check" ? "mapping_result" : type == "prepare" ? "prepared" : "done"]
                do {
                    if let target { defer { session.close() }; result["rtt_ms"] = try session.punch(target) }
                    else if type == "mapping_check" { try session.checkMappings() }
                    else { try session.prepare() }
                } catch { session.close(); result["type"] = "error"; result["error_type"] = directErrorName(error) }
                result.merge(session.stats) { first, _ in first }
                self?.post("directTest", generation: round, result)
            }
        } else { throw DirectError.invalid }
    }
    private func endpoint(_ object: [String: Any]) throws -> DirectEndpoint {
        guard let host = object["host"] as? String, let port = object["port"] as? Int else { throw DirectError.invalid }
        return try DirectEndpoint(host, port)
    }
}
