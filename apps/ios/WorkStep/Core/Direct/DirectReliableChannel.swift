import Foundation
import CryptoKit

// WSD2 wire format is shared with Android and daemon/udp_direct.py.
// State belongs to one I/O worker. A retransmission always gets a fresh AES-GCM nonce.
final class DirectReliableChannel {
    struct Segment { var sequence: UInt64; var kind: UInt8; var payload: Data; var sent: TimeInterval; var rto: TimeInterval }
    let sendKey: SymmetricKey
    let receiveKey: SymmetricKey
    private var packetSequence: UInt64 = 0, maxReceived: UInt64 = 0, replay: UInt64 = 0
    private var nextMessage: UInt64 = 1, ack: UInt64 = 0
    private var inflight: [UInt64: Segment] = [:], outOfOrder: [UInt64: (UInt8, Data)] = [:]
    private var pending: [(UInt8, Data)] = []
    private var assembled = Data()
    private var assemblyBinary: Bool?
    private var ackDirty = false
    var closed = false
    var emit: (Data) throws -> Void
    var deliver: (Data, Bool) -> Void
    var canEnqueue: Bool { pending.count < 16384 }

    init(master: Data, client: Data, server: Data, emit: @escaping (Data) throws -> Void, deliver: @escaping (Data, Bool) -> Void) {
        sendKey = SymmetricKey(data: directHMAC(master, Data("c2s".utf8) + client + server))
        receiveKey = SymmetricKey(data: directHMAC(master, Data("s2c".utf8) + client + server))
        self.emit = emit; self.deliver = deliver
    }
    func enqueue(_ data: Data, binary: Bool) throws {
        guard data.count <= 16 * 1024 * 1024, pending.count + max(1, (data.count + 1099) / 1100) <= 32768 else { throw DirectError.invalid }
        let count = max(1, (data.count + 1099) / 1100)
        for i in 0..<count {
            pending.append((binary ? (i == count - 1 ? 0x13 : 0x12) : (i == count - 1 ? 0x11 : 0x10), data.subdata(in: min(i * 1100, data.count)..<min((i + 1) * 1100, data.count))))
        }
    }
    func send(_ kind: UInt8, sequence: UInt64 = 0, data: Data = Data()) throws {
        guard packetSequence < UInt64.max else { throw DirectError.closed }
        packetSequence += 1
        var header = Data("WSD2".utf8); header.append(contentsOf: [kind, 0]); header.put(packetSequence, 8); header.put(sequence, 4); header.put(ack, 4)
        var mask: UInt64 = 0
        for bit in 0..<32 where outOfOrder[ack + 1 + UInt64(bit)] != nil { mask |= 1 << bit }
        header.put(mask, 4)
        var nonce = Data("WSD2".utf8); nonce.put(packetSequence, 8)
        let sealed = try AES.GCM.seal(data, using: sendKey, nonce: AES.GCM.Nonce(data: nonce), authenticating: header)
        try emit(header + sealed.ciphertext + sealed.tag)
        ackDirty = false
    }
    @discardableResult func receive(_ data: Data) throws -> Bool {
        guard data.count >= 42, data.prefix(4) == Data("WSD2".utf8) else { return false }
        let sequence = data.number(6, 8)
        guard sequence > 0 else { return false }
        if sequence <= maxReceived {
            let diff = maxReceived - sequence
            if diff >= 64 || (replay & (1 << diff)) != 0 { return false }
        }
        let header = data.subdata(in: 0..<26)
        var nonce = Data("WSD2".utf8); nonce.put(sequence, 8)
        guard let sealed = try? AES.GCM.SealedBox(nonce: AES.GCM.Nonce(data: nonce), ciphertext: data.subdata(in: 26..<data.count - 16), tag: data.suffix(16)),
              let payload = try? AES.GCM.open(sealed, using: receiveKey, authenticating: header) else { return false }
        if sequence > maxReceived {
            let shift = sequence - maxReceived
            replay = shift < 64 ? (replay << shift) | 1 : 1; maxReceived = sequence
        } else { replay |= 1 << (maxReceived - sequence) }
        let remoteAck = data.number(18, 4), sack = data.number(22, 4)
        inflight = inflight.filter { key, _ in key > remoteAck && !(key <= remoteAck + 32 && (sack & (1 << (key - remoteAck - 1))) != 0) }
        let kind = data[4], message = data.number(14, 4)
        if kind == 0x40 { closed = true }
        else if kind == 0x30 { try send(0x31) }
        else if [0x10, 0x11, 0x12, 0x13].contains(kind) {
            if message > ack && message <= ack + 512 && outOfOrder[message] == nil { outOfOrder[message] = (kind, payload) }
            while let (partKind, part) = outOfOrder.removeValue(forKey: ack + 1) {
                ack += 1
                let binary = partKind == 0x12 || partKind == 0x13
                if let assemblyBinary, assemblyBinary != binary { throw DirectError.invalid }
                assemblyBinary = binary
                guard assembled.count + part.count <= 16 * 1024 * 1024 else { throw DirectError.invalid }
                assembled.append(part)
                if partKind == 0x11 || partKind == 0x13 { deliver(assembled, binary); assembled.removeAll(keepingCapacity: true); assemblyBinary = nil }
            }
            ackDirty = true
        }
        return true
    }
    func tick() throws {
        if ackDirty { try send(0x20) }
        while inflight.count < 64 && !pending.isEmpty {
            guard nextMessage <= UInt64(UInt32.max) else { throw DirectError.closed }
            let (kind, data) = pending.removeFirst(), seq = nextMessage; nextMessage += 1
            inflight[seq] = Segment(sequence: seq, kind: kind, payload: data, sent: DirectClock.now, rto: 0.15)
            try send(kind, sequence: seq, data: data)
        }
        var count = 0
        for key in inflight.keys.sorted() {
            guard var segment = inflight[key], DirectClock.now - segment.sent >= segment.rto else { continue }
            segment.sent = DirectClock.now; segment.rto = min(1.5, segment.rto * 1.5); inflight[key] = segment
            try send(segment.kind, sequence: key, data: segment.payload)
            count += 1; if count >= 8 { break }
        }
    }
}
