import CoreBluetooth

/// The M button of Marshall headphones. They announce every press over Bluetooth LE, whatever action is set in
/// the Marshall app. An event is three bytes: button (0 = M, 1 = ANC), kind of press (0 = single, 1 = double), action.
/// Only the double press calls Claude: the single one keeps its own action (Soundstage).
/// Only listens: nothing is written to the headphones.
@MainActor final class MButton: NSObject, @preconcurrency CBCentralManagerDelegate, @preconcurrency CBPeripheralDelegate {
    var onPress: () -> Void = {}
    var onReady: (Bool) -> Void = { _ in }
    var onDiag: (String) -> Void = { _ in }

    private static let service = CBUUID(string: "FCCD")
    private static let event = CBUUID(string: "0000000C-1337-1DEA-FEED-C0FFEE70C0DE")
    private static let config = CBUUID(string: "0000000D-1337-1DEA-FEED-C0FFEE70C0DE")
    private static let saved = "marshall"
    private var tries = 0
    private var central: CBCentralManager?
    private var headphones: CBPeripheral?
    private var name = ""            // the headphones that play now: a stranger's pair in the street must not match
    private var on = false
    private var last = Date.distantPast

    func start(headphones name: String) {
        self.name = name; on = true
        if central == nil { central = CBCentralManager(delegate: self, queue: .main, options: [CBCentralManagerOptionRestoreIdentifierKey: "m-button"]) } else if headphones == nil { find() }
    }

    func stop() {
        on = false
        central?.stopScan()
        if let h = headphones { central?.cancelPeripheralConnection(h) }
        headphones = nil
        onReady(false)
    }

    /// iOS ended the app and started it again because the headphones did something.
    func centralManager(_ c: CBCentralManager, willRestoreState d: [String: Any]) {
        guard let p = (d[CBCentralManagerRestoredStatePeripheralsKey] as? [CBPeripheral])?.first else { return }
        onDiag("M button: restored, \(p.state == .connected ? "connected" : "waiting")")
        headphones = p; p.delegate = self
    }

    func centralManagerDidUpdateState(_ c: CBCentralManager) {
        if c.state == .poweredOn { 
            guard on else { return }
            // a restored link: `connect` again is harmless and brings didConnect, which subscribes anew
            if let p = headphones { c.connect(p) } else { find() }
        } else {
            headphones = nil; onReady(false)
            if c.state == .unauthorized { onDiag("M button: no Bluetooth permission") }
        }
    }

    private func find() {
        guard let c = central, c.state == .poweredOn else { return }
        if let s = UserDefaults.standard.string(forKey: Self.saved), let id = UUID(uuidString: s),
           let p = c.retrievePeripherals(withIdentifiers: [id]).first { return connect(p) }
        // Not retrieveConnectedPeripherals: it gives the classic link that carries the sound. The same services are
        // listed there, but reads come back empty and subscribing fails. Only the LE side works, found by scanning.
        onDiag("M button: scanning for \(name)")
        c.scanForPeripherals(withServices: [Self.service], options: [CBCentralManagerScanOptionAllowDuplicatesKey: true])
    }

    private func matches(_ n: String?) -> Bool { !name.isEmpty && n?.hasPrefix(name) == true }

    private func connect(_ p: CBPeripheral) {
        headphones = p; p.delegate = self
        central?.connect(p)          // waits without a timeout, also in the background
    }

    func centralManager(_ c: CBCentralManager, didDiscover p: CBPeripheral, advertisementData a: [String: Any], rssi: NSNumber) {
        let n = a[CBAdvertisementDataLocalNameKey] as? String ?? p.name
        onDiag("M button: found \(n ?? "?") \(rssi)")
        guard matches(n), rssi.intValue > -75, rssi.intValue < 0 else { return }
        c.stopScan()
        connect(p)
    }

    func centralManager(_ c: CBCentralManager, didConnect p: CBPeripheral) { onDiag("M button: link to \(p.name ?? "?")"); p.discoverServices([Self.service]) }

    func centralManager(_ c: CBCentralManager, didFailToConnect p: CBPeripheral, error: Error?) {
        onDiag("M button: connection failed, \(error?.localizedDescription ?? "")")
        UserDefaults.standard.removeObject(forKey: Self.saved)
        headphones = nil
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in if let self, self.on, self.headphones == nil { self.find() } }
    }

    func centralManager(_ c: CBCentralManager, didDisconnectPeripheral p: CBPeripheral, error: Error?) {
        guard p === headphones else { return }
        onReady(false); onDiag("M button: disconnected, \(error?.localizedDescription ?? "")")
        if on { c.connect(p) }
    }

    func peripheral(_ p: CBPeripheral, didDiscoverServices error: Error?) {
        if let error { onDiag("M button: services, \(Self.text(error))") }
        for s in p.services ?? [] { p.discoverCharacteristics(nil, for: s) }
    }

    func peripheral(_ p: CBPeripheral, didDiscoverCharacteristicsFor s: CBService, error: Error?) {
        let all = s.characteristics ?? []
        onDiag("M button: ancs \(p.ancsAuthorized), " + all.map { "\($0.uuid.uuidString.prefix(8).suffix(4)):\(String($0.properties.rawValue, radix: 16))\($0.isNotifying ? "*" : "")" }.joined(separator: " "))
        // reading a protected value first makes iOS encrypt the link, which the subscription needs
        if let ch = all.first(where: { $0.uuid == Self.config }) { p.readValue(for: ch) }
        tries = 0
        subscribe(p, after: 1)
    }

    private func subscribe(_ p: CBPeripheral, after s: Double) {
        DispatchQueue.main.asyncAfter(deadline: .now() + s) { [weak self] in
            guard let self, self.on, p.state == .connected,
                  let ch = p.services?.flatMap({ $0.characteristics ?? [] }).first(where: { $0.uuid == Self.event }) else { return }
            self.tries += 1
            p.setNotifyValue(true, for: ch)
        }
    }

    func peripheral(_ p: CBPeripheral, didUpdateNotificationStateFor ch: CBCharacteristic, error: Error?) {
        onDiag("M button: \(ch.uuid.uuidString.prefix(8)) try \(tries) \(error.map(Self.text) ?? "subscribed"), notifying \(ch.isNotifying)")
        if error == nil {
            UserDefaults.standard.set(p.identifier.uuidString, forKey: Self.saved)
        } else if tries < 6 { subscribe(p, after: Double(tries) * 2) }
        onReady(error == nil && ch.isNotifying)
    }

    private static func text(_ e: Error) -> String { "\((e as NSError).domain) \((e as NSError).code) \(e.localizedDescription)" }

    func peripheral(_ p: CBPeripheral, didUpdateValueFor ch: CBCharacteristic, error: Error?) {
        if ch.uuid != Self.event {
            onDiag("M button: read \(ch.uuid.uuidString.prefix(8)) \(error.map(Self.text) ?? (ch.value ?? Data()).map { String(format: "%02x", $0) }.joined())")
            return
        }
        guard let v = ch.value, !v.isEmpty else { return }
        onDiag("M button event \(v.map { String(format: "%02x", $0) }.joined())")
        guard v.count >= 2, v[v.startIndex] == 0, v[v.startIndex + 1] == 1, Date().timeIntervalSince(last) > 0.4 else { return }
        last = Date()
        onPress()
    }
}
