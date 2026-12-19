import AVFoundation
import CallKit

/// iOS lets only a call stop another app's music and open the microphone from the background, so there the
/// conversation with Claude is shown as a call. iOS itself gives the sound back to the music when it ends.
@MainActor final class Call: NSObject, @preconcurrency CXProviderDelegate {
    var onActive: () -> Void = {}
    var onEnd: () -> Void = {}          // hung up from the lock screen or with the headphones
    var onClosed: () -> Void = {}       // the call has given the sound back, or never got it
    var onDiag: (String) -> Void = { _ in }

    private(set) var busy = false       // from `begin` to `onClosed`
    private let controller = CXCallController(queue: .main)
    private var id: UUID?
    private(set) var mine: Set<UUID> = []       // this app's own calls
    private var active = false
    private static var config: CXProviderConfiguration {
        let c = CXProviderConfiguration()
        c.supportsVideo = false
        c.maximumCallGroups = 1
        c.maximumCallsPerCallGroup = 1
        c.supportedHandleTypes = [.generic]
        c.includesCallsInRecents = false
        c.ringtoneSound = "chime.wav"              // soft: it plays over the music for a moment
        return c
    }
    private lazy var provider: CXProvider = {
        let p = CXProvider(configuration: Self.config)
        p.setDelegate(self, queue: .main)
        return p
    }()
    private let claude = CXHandle(type: .generic, value: "Claude")

    /// Claude calls and the app answers by itself; if iOS refuses that, it rings until answered by hand.
    /// Not an outgoing call: from the background iOS rejects it (requesttransaction error 6).
    func begin() {
        guard !busy else { return }
        busy = true; active = false
        let new = UUID()
        id = new; mine.insert(new)
        let u = CXCallUpdate()
        u.remoteHandle = claude; u.localizedCallerName = "Claude"
        u.hasVideo = false; u.supportsHolding = false; u.supportsGrouping = false; u.supportsUngrouping = false; u.supportsDTMF = false
        provider.configuration = Self.config        // iOS 27 may otherwise never hand over the sound (Apple forums, 837211)
        provider.reportNewIncomingCall(with: new, update: u) { [weak self] e in
            DispatchQueue.main.async { MainActor.assumeIsolated {
                guard let self, self.id == new else { return }
                self.onDiag("incoming call: \(e.map { "\($0)" } ?? "ok")")
                guard e == nil else { self.id = nil; return self.close() }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                    guard self.id == new, !self.active else { return }
                    self.request(CXAnswerCallAction(call: new), "answer") { _ in self.expect(new, within: 25) }
                }
            } }
        }
    }

    private func request(_ a: CXCallAction, _ what: String, then: @escaping (Bool) -> Void) {
        controller.request(CXTransaction(action: a)) { [weak self] e in
            DispatchQueue.main.async { MainActor.assumeIsolated {
                self?.onDiag("\(what): \(e.map { "\($0)" } ?? "ok")")
                then(e == nil)
            } }
        }
    }

    /// The sound must come soon after the call starts, otherwise give up.
    private func expect(_ call: UUID, within s: Double) {
        DispatchQueue.main.asyncAfter(deadline: .now() + s) { [weak self] in
            guard let self, self.id == call, !self.active else { return }
            self.onDiag("call: no sound in \(Int(s)) s")
            self.id = nil
            self.provider.reportCall(with: call, endedAt: nil, reason: .unanswered)
            self.close()
        }
    }

    func end() {
        guard let id else { return }
        self.id = nil
        request(CXEndCallAction(call: id), "end") { [weak self] ok in
            guard let self else { return }
            if !ok { self.provider.reportCall(with: id, endedAt: nil, reason: .remoteEnded) }
            self.closeSoon()
        }
    }

    private func closeSoon() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { [weak self] in if self?.id == nil { self?.close() } }
    }

    private func close() {
        guard busy else { return }
        busy = false; active = false
        onClosed()
    }

    func providerDidReset(_ provider: CXProvider) { id = nil; onEnd(); close() }

    func provider(_ provider: CXProvider, perform action: CXAnswerCallAction) {
        try? AVAudioSession.sharedInstance().setCategory(.playAndRecord, mode: .default, options: [.allowBluetoothHFP, .defaultToSpeaker])
        action.fulfill()
    }

    func provider(_ provider: CXProvider, didActivate audioSession: AVAudioSession) {
        onDiag("call: sound is on")
        guard id != nil else { return }
        active = true
        onActive()
    }

    func provider(_ provider: CXProvider, didDeactivate audioSession: AVAudioSession) {
        onDiag("call: sound is off")
        if id == nil { close() }
    }

    func provider(_ provider: CXProvider, perform action: CXEndCallAction) {
        let mine = id != nil
        id = nil
        action.fulfill()
        guard mine else { return }
        onDiag("call: hung up by hand")
        onEnd(); closeSoon()
    }
}

/// Calls of the phone and of other apps (Telegram, WhatsApp, Zoom): Claude keeps quiet during them.
@MainActor final class OtherCalls: NSObject, @preconcurrency CXCallObserverDelegate {
    var onChange: () -> Void = {}
    private(set) var on = false
    private let observer = CXCallObserver()
    private let mine: () -> Set<UUID>

    init(mine: @escaping () -> Set<UUID>) {
        self.mine = mine
        super.init()
        observer.setDelegate(self, queue: .main)
    }

    func callObserver(_ o: CXCallObserver, callChanged: CXCall) {
        let own = mine()
        let now = o.calls.contains { !$0.hasEnded && !own.contains($0.uuid) }
        guard now != on else { return }
        on = now
        onChange()
    }
}
