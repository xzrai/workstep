import Foundation
import Darwin
import CryptoKit

// All network work runs on the bridge worker, never on the UI thread.
// Cancellation only flips a flag; the worker owns descriptor closure to avoid fd reuse races.
final class DirectSocketPool {
    private let lock = NSLock()
    private var stopped = false
    private var descriptors: Set<Int32> = []
    var cancelled: Bool { lock.lock(); defer { lock.unlock() }; return stopped }
    func cancel() { lock.lock(); stopped = true; lock.unlock() }
    func check() throws { if cancelled { throw DirectError.cancelled } }
    func close(_ fd: Int32) { if descriptors.remove(fd) != nil { Darwin.close(fd) } }
    func closeAll() { for fd in descriptors { Darwin.close(fd) }; descriptors.removeAll() }
    deinit { closeAll() }
    func socket(udp: Bool, port: Int = 0) throws -> Int32 {
        try check()
        let fd = Darwin.socket(AF_INET, udp ? SOCK_DGRAM : SOCK_STREAM, 0)
        guard fd >= 0 else { throw DirectError.system(errno) }
        descriptors.insert(fd)
        do {
            var yes: Int32 = 1
            setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, 4)
            setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, 4)
            if !udp { setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, &yes, 4) }
            guard fcntl(fd, F_SETFL, O_NONBLOCK) >= 0 else { throw DirectError.system(errno) }
            var addr = try DirectEndpoint("0.0.0.0", port, allowZero: true).address
            let result = withUnsafePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
            guard result == 0 else { throw DirectError.system(errno) }
            return fd
        } catch { close(fd); throw error }
    }
    func localPort(_ fd: Int32) throws -> Int {
        var addr = sockaddr_in(), len = socklen_t(MemoryLayout<sockaddr_in>.size)
        guard withUnsafeMutablePointer(to: &addr, { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { getsockname(fd, $0, &len) } }) == 0 else { throw DirectError.system(errno) }
        return Int(UInt16(bigEndian: addr.sin_port))
    }
    func wait(_ fd: Int32, events: Int16, until: TimeInterval) throws {
        while DirectClock.now < until {
            try check()
            var item = pollfd(fd: fd, events: events, revents: 0)
            let result = poll(&item, 1, 10)
            if result > 0 { return }
            if result < 0 && errno != EINTR { throw DirectError.system(errno) }
        }
        throw DirectError.timeout
    }
    func connect(_ fd: Int32, _ endpoint: DirectEndpoint, until: TimeInterval) throws {
        var addr = endpoint.address
        let result = withUnsafePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        if result == 0 { return }
        guard errno == EINPROGRESS else { throw DirectError.system(errno) }
        try wait(fd, events: Int16(POLLOUT), until: until)
        var error: Int32 = 0, len: socklen_t = 4
        guard getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) == 0, error == 0 else { throw DirectError.system(error == 0 ? errno : error) }
    }
    func write(_ fd: Int32, _ data: Data, until: TimeInterval) throws {
        var offset = 0
        while offset < data.count {
            try wait(fd, events: Int16(POLLOUT), until: until)
            let n = data.withUnsafeBytes { Darwin.send(fd, $0.baseAddress!.advanced(by: offset), data.count - offset, 0) }
            if n < 0 && [EAGAIN, EINTR].contains(errno) { continue }
            guard n > 0 else { throw DirectError.system(errno) }
            offset += n
        }
    }
    func read(_ fd: Int32, count: Int, until: TimeInterval) throws -> Data {
        var result = Data()
        while result.count < count {
            try wait(fd, events: Int16(POLLIN), until: until)
            var bytes = [UInt8](repeating: 0, count: count - result.count)
            let n = Darwin.recv(fd, &bytes, bytes.count, 0)
            if n < 0 && [EAGAIN, EINTR].contains(errno) { continue }
            guard n > 0 else { throw DirectError.closed }
            result.append(contentsOf: bytes.prefix(n))
        }
        return result
    }
    func line(_ fd: Int32, until: TimeInterval) throws -> String {
        var result = Data()
        for _ in 0..<2048 {
            let byte = try read(fd, count: 1, until: until)
            if byte[0] == 10 { return String(decoding: result, as: UTF8.self) }
            result.append(byte)
        }
        throw DirectError.invalid
    }
    func accept(_ fd: Int32, host: String, until: TimeInterval) throws -> Int32 {
        while DirectClock.now < until {
            try wait(fd, events: Int16(POLLIN), until: until)
            var addr = sockaddr_in(), len = socklen_t(MemoryLayout<sockaddr_in>.size)
            let incoming = withUnsafeMutablePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.accept(fd, $0, &len) } }
            if incoming < 0 { continue }
            guard DirectEndpoint(addr).host == host else { Darwin.close(incoming); continue }
            descriptors.insert(incoming)
            _ = fcntl(incoming, F_SETFL, O_NONBLOCK)
            var yes: Int32 = 1; setsockopt(incoming, SOL_SOCKET, SO_NOSIGPIPE, &yes, 4)
            return incoming
        }
        throw DirectError.timeout
    }
    func send(_ fd: Int32, _ data: Data, to target: DirectEndpoint) throws {
        try check()
        var addr = target.address
        let n = data.withUnsafeBytes { bytes in
            withUnsafePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { sendto(fd, bytes.baseAddress, bytes.count, 0, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        }
        guard n == data.count else { throw DirectError.system(errno) }
    }
    func receive(_ fd: Int32) throws -> (Data, DirectEndpoint)? {
        try check()
        var bytes = [UInt8](repeating: 0, count: 65536), addr = sockaddr_in(), len = socklen_t(MemoryLayout<sockaddr_in>.size)
        let n = withUnsafeMutablePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { recvfrom(fd, &bytes, bytes.count, 0, $0, &len) } }
        if n < 0 && [EAGAIN, EINTR].contains(errno) { return nil }
        guard n >= 0 else { throw DirectError.system(errno) }
        return (Data(bytes.prefix(n)), DirectEndpoint(addr))
    }
}

enum DirectClock { static var now: TimeInterval { ProcessInfo.processInfo.systemUptime } }
enum DirectError: Error { case cancelled, timeout, invalid, ipv4Required, closed, system(Int32) }
struct DirectEndpoint: Equatable {
    var address: sockaddr_in
    var port: Int { Int(UInt16(bigEndian: address.sin_port)) }
    var host: String { var ip = address.sin_addr; var buf = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN)); inet_ntop(AF_INET, &ip, &buf, socklen_t(buf.count)); return String(cString: buf) }
    var description: String { "\(host):\(port)" }
    var isPrivate: Bool { let b = host.split(separator: ".").compactMap { Int($0) }; return b.count == 4 && (b[0] == 127 || b[0] == 10 || (b[0] == 172 && (16...31).contains(b[1])) || (b[0] == 192 && b[1] == 168) || (b[0] == 169 && b[1] == 254)) }
    init(_ addr: sockaddr_in) { address = addr }
    init(_ host: String, _ port: Int, allowZero: Bool = false) throws {
        guard (allowZero ? 0...65535 : 1...65535).contains(port) else { throw DirectError.invalid }
        address = sockaddr_in(); address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size); address.sin_family = sa_family_t(AF_INET); address.sin_port = UInt16(port).bigEndian
        guard inet_pton(AF_INET, host, &address.sin_addr) == 1 else { throw DirectError.invalid }
    }
    static func resolve(_ host: String, _ port: Int) throws -> Self {
        var hints = addrinfo(); hints.ai_family = AF_INET
        var result: UnsafeMutablePointer<addrinfo>?
        guard getaddrinfo(host, nil, &hints, &result) == 0, let first = result else { throw DirectError.invalid }
        defer { freeaddrinfo(result) }
        var addr = first.pointee.ai_addr.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { $0.pointee }
        addr.sin_port = UInt16(port).bigEndian
        return Self(addr)
    }
    static func == (a: Self, b: Self) -> Bool { a.address.sin_addr.s_addr == b.address.sin_addr.s_addr && a.port == b.port }
    func validatePeer(mappedHost: String) throws {
        let first = Int(host.split(separator: ".")[0]) ?? 0
        guard first > 0 && first < 224, host != "255.255.255.255", (try DirectEndpoint(mappedHost, 1)).isPrivate || !isPrivate else { throw DirectError.invalid }
    }
}
extension Data {
    init(hex: String) throws {
        guard hex.count == 64, hex.allSatisfy({ "0123456789abcdef".contains($0) }) else { throw DirectError.invalid }
        self.init((0..<32).map { i in let start = hex.index(hex.startIndex, offsetBy: i * 2); return UInt8(hex[start..<hex.index(start, offsetBy: 2)], radix: 16)! })
    }
    var hex: String { map { String(format: "%02x", $0) }.joined() }
    static func random(_ count: Int) -> Data { Data((0..<count).map { _ in UInt8.random(in: 0...255) }) }
    func number(_ offset: Int, _ count: Int) -> UInt64 { self[offset..<offset + count].reduce(0) { ($0 << 8) | UInt64($1) } }
    mutating func put(_ value: UInt64, _ count: Int) { for shift in (0..<count).reversed() { append(UInt8(truncatingIfNeeded: value >> (shift * 8))) } }
}
func directHMAC(_ key: Data, _ data: Data) -> Data { Data(HMAC<SHA256>.authenticationCode(for: data, using: SymmetricKey(data: key))) }
func directVerify(_ key: Data, _ data: Data, _ tag: Data) -> Bool { HMAC<SHA256>.isValidAuthenticationCode(tag, authenticating: data, using: SymmetricKey(data: key)) }

enum DirectSTUN {
    static func request(_ nonce: Data) -> Data { var data = Data([0,1,0,0,0x21,0x12,0xa4,0x42]); data.append(nonce); return data }
    static func parse(_ data: Data, nonce: Data) throws -> DirectEndpoint {
        guard data.count >= 20, data.number(0, 2) == 0x101, data.number(4, 4) == 0x2112a442, data.subdata(in: 8..<20) == nonce,
              data.count == 20 + Int(data.number(2, 2)), data.count <= 4116 else { throw DirectError.invalid }
        var offset = 20
        var mapped: DirectEndpoint?
        while offset + 4 <= data.count {
            let kind = data.number(offset, 2), length = Int(data.number(offset + 2, 2)); offset += 4
            let end = offset + ((length + 3) / 4) * 4
            guard end <= data.count else { throw DirectError.invalid }
            if kind == 0x20 {
                guard length >= 4, data[offset] == 0 else { throw DirectError.invalid }
                guard data[offset + 1] == 1 else { throw DirectError.ipv4Required }
                guard length == 8 else { throw DirectError.invalid }
                let port = Int(data.number(offset + 2, 2) ^ 0x2112), ip = data.number(offset + 4, 4) ^ 0x2112a442
                mapped = try DirectEndpoint([24,16,8,0].map { String((ip >> $0) & 255) }.joined(separator: "."), port)
            }
            offset = end
        }
        guard offset == data.count, let mapped else { throw DirectError.invalid }; return mapped
    }
    static func observe(_ pool: DirectSocketPool, fd: Int32, target: DirectEndpoint, udp: Bool) throws -> DirectEndpoint {
        let nonce = Data.random(12), request = request(nonce)
        if !udp {
            let deadline = DirectClock.now + 1.5
            try pool.write(fd, request, until: deadline)
            let header = try pool.read(fd, count: 20, until: deadline), size = Int(header.number(2, 2))
            guard size <= 4096 else { throw DirectError.invalid }
            return try parse(header + pool.read(fd, count: size, until: deadline), nonce: nonce)
        }
        for delay in [0.5, 1.0, 1.5] {
            try pool.send(fd, request, to: target)
            let until = DirectClock.now + delay
            while DirectClock.now < until {
                try pool.check()
                if let (data, source) = try pool.receive(fd), source == target,
                   data.count >= 20, data.subdata(in: 8..<20) == nonce {
                    return try parse(data, nonce: nonce)
                }
                usleep(5000)
            }
        }
        throw DirectError.timeout
    }
}
