import AVFoundation

/// Microphone in (16 kHz mono int16 chunks) and speech out. Between conversations it stays in standby.
final class Audio {
    var onChunk: (Data) -> Void = { _ in }
    var onPlayed: () -> Void = {}
    var onProblem: (String) -> Void = { _ in }

    /// Sound started to arrive; true for a Bluetooth headset.
    var onLive: (Bool) -> Void = { _ in }
    /// Another call or app took the microphone, or gave it back.
    var onInterrupted: () -> Void = {}
    /// The microphone is open but nobody talks with Claude: troubles are repaired quietly, not shown.
    var parked = false
    /// Standby broke (a real call, other headphones): without its sound iOS puts the app to sleep.
    var onAsleep: () -> Void = {}
    /// What the microphone does, for the server's log.
    var onDiag: (String) -> Void = { _ in }

    // rebuilt on every restart: an old engine keeps the input format from before the headphones switched to
    // call mode, and then its tap stays silent without any error
    private var engine = AVAudioEngine()
    private var player = AVAudioPlayerNode()
    private var cues = AVAudioPlayerNode()
    private let out = AVAudioFormat(standardFormatWithSampleRate: 24000, channels: 1)!
    private let wire = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
    /// standby: silent playback that mixes with music and keeps the app alive, the microphone is closed.
    private enum Mode { case off, standby, live }
    private var mode = Mode.off
    private var running: Bool { mode == .live }
    private var tapped = false
    private var pending = 0          // speech buffers not played yet
    private var generation = 0       // callbacks of stopped buffers are ignored
    private var ended = false
    private var watchers: [NSObjectProtocol] = []
    private var phoneMic = false, mix = false
    private(set) var interrupted = false  // a call has the microphone
    private var heard = false        // sound has come since the last restart
    private var ducking = false
    /// The conversation is a call: iOS turns the session on and off, not this class.
    var inCall = false
    private var lastChunk = Date()
    private var silentRestarts = 0
    private var watchdog: Timer?

    func start(phoneMic: Bool, mix: Bool) throws {
        (self.phoneMic, self.mix) = (phoneMic, mix)
        let old = mode
        mode = .live; interrupted = false; silentRestarts = 0; ducking = false
        if watchers.isEmpty { watch() }
        do { try restart() } catch { mode = old; throw error }
    }

    /// Close the microphone, let the paused music go on and stay alive for the M button and news from the Mac.
    func standby() throws {
        let wasLive = mode == .live
        stopSpeech()
        mode = .standby; interrupted = false; ducking = false
        if watchers.isEmpty { watch() }
        if wasLive {
            closeInput(); engine.stop()
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
        do { try restart() } catch { mode = .off; throw error }
    }

    var alive: Bool { mode != .off && engine.isRunning }

    /// The iPhone's microphone is open next to the music, so a conversation can start at once, also in the background.
    var ready: Bool { mode == .live && phoneMic && mix && !interrupted && heard && engine.isRunning && Date().timeIntervalSince(lastChunk) < 2 }

    /// The music gets quieter while one of them speaks. It is not paused: from the background iOS does not allow that.
    func duck(_ on: Bool) {
        guard mode == .live, mix, on != ducking else { return }
        ducking = on
        do { try setCategory() } catch { onDiag("duck \(on): \(error)") }
    }

    private func setCategory() throws {
        // Headset microphone = call quality (HFP). Phone microphone = the headphones stay in music quality (A2DP).
        let live = mode == .live
        var o: AVAudioSession.CategoryOptions = [.defaultToSpeaker, phoneMic || !live ? .allowBluetoothA2DP : .allowBluetoothHFP]
        if mix || !live { o.insert(.mixWithOthers) }
        if ducking { o.insert(.duckOthers) }
        try AVAudioSession.sharedInstance().setCategory(.playAndRecord, mode: .default, options: o)
    }

    private func closeInput() { if tapped { engine.inputNode.removeTap(onBus: 0); tapped = false } }

    func stop() {
        mode = .off
        defer { if !inCall { try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation) } }
        watchdog?.invalidate(); watchdog = nil
        watchers.forEach(NotificationCenter.default.removeObserver); watchers = []
        stopSpeech()
        closeInput()
        engine.stop()
    }

    /// Music or a video of another app plays now.
    var othersPlay: Bool { AVAudioSession.sharedInstance().isOtherAudioPlaying }

    /// Name of the Bluetooth headphones that play now.
    var headset: String? {
        AVAudioSession.sharedInstance().currentRoute.outputs.first { [.bluetoothHFP, .bluetoothA2DP, .bluetoothLE].contains($0.portType) }?.portName
    }

    var route: String {
        let r = AVAudioSession.sharedInstance().currentRoute
        return "\(r.inputs.first?.portName ?? "no microphone") → \(r.outputs.first?.portName ?? "no output")"
    }

    private func restart() throws {
        let s = AVAudioSession.sharedInstance()
        let live = mode == .live
        try setCategory()
        if !inCall { try s.setActive(true) }
        if live, phoneMic { try s.setPreferredInput(s.availableInputs?.first { $0.portType == .builtInMic }) }
        closeInput()
        engine.stop()
        engine = AVAudioEngine(); player = AVAudioPlayerNode(); cues = AVAudioPlayerNode()
        #if DEBUG
        // a run on a recorded phrase is silent: the simulator would talk through the Mac's speakers
        if ProcessInfo.processInfo.environment["EARSHOT_PCM"] != nil { engine.mainMixerNode.outputVolume = 0 }
        #endif
        for n in [player, cues] { engine.attach(n); engine.connect(n, to: engine.mainMixerNode, format: out) }
        lastChunk = Date(); heard = false
        if !live {                                  // the input is not touched at all: no microphone, no orange dot
            let silence = AVAudioPCMBuffer(pcmFormat: out, frameCapacity: 24000)!
            silence.frameLength = 24000
            engine.prepare()
            try engine.start()
            player.scheduleBuffer(silence, at: nil, options: .loops)
            player.play(); cues.play()
            return
        }
        let input = engine.inputNode
        guard input.outputFormat(forBus: 0).sampleRate > 0 else {
            throw NSError(domain: "audio", code: 1, userInfo: [NSLocalizedDescriptionKey: "Microphone unavailable"])
        }
        #if DEBUG
        if let path = ProcessInfo.processInfo.environment["EARSHOT_PCM"] { feed(path); engine.prepare(); try engine.start(); player.play(); cues.play(); return }
        #endif
        var conv: AVAudioConverter?
        // format nil and a converter made from the first buffer: the real format is known only when sound arrives
        tapped = true
        input.installTap(onBus: 0, bufferSize: 3000, format: nil) { [weak self] buf, _ in
            guard let self else { return }
            if conv == nil || conv!.inputFormat != buf.format {
                conv = AVAudioConverter(from: buf.format, to: self.wire)
                let f = "\(buf.format)"
                DispatchQueue.main.async {
                    self.onDiag("microphone delivers \(f), \(self.route)")
                    self.onLive(AVAudioSession.sharedInstance().currentRoute.inputs.first?.portType == .bluetoothHFP)
                }
            }
            guard let conv, let b = AVAudioPCMBuffer(pcmFormat: self.wire, frameCapacity: AVAudioFrameCount(Double(buf.frameLength) * 16000 / buf.format.sampleRate) + 32) else { return }
            var fed = false
            conv.convert(to: b, error: nil) { _, st in
                if fed { st.pointee = .noDataNow; return nil }
                fed = true; st.pointee = .haveData; return buf
            }
            guard b.frameLength > 0, let p = b.int16ChannelData else { return }
            let d = Data(bytes: p[0], count: Int(b.frameLength) * 2)
            DispatchQueue.main.async { self.lastChunk = Date(); self.silentRestarts = 0; self.heard = true; self.onChunk(d) }
        }
        engine.prepare()
        try engine.start()
        player.play(); cues.play()
    }

    #if DEBUG
    /// Simulator tests: a raw 16 kHz int16 file, then silence, instead of the microphone.
    private var feeder: Timer?
    private func feed(_ path: String) {
        guard feeder == nil, let d = FileManager.default.contents(atPath: path) else { return }
        var i = 0
        DispatchQueue.main.async { self.onLive(false) }
        feeder = .scheduledTimer(withTimeInterval: 0.064, repeats: true) { [weak self] _ in
            self?.lastChunk = Date(); self?.heard = true
            self?.onChunk(i + 2048 <= d.count ? Data(d[i..<(i + 2048)]) : Data(count: 2048)); i += 2048
        }
    }
    #endif

    private func watch() {
        watchdog = .scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            guard let self, self.running, !self.interrupted else { return }
            #if DEBUG
            if self.feeder != nil { return }
            #endif
            let wait = min(30, 2.5 * Double(self.silentRestarts + 1))
            guard Date().timeIntervalSince(self.lastChunk) > wait else { return }
            self.silentRestarts += 1
            self.onDiag("no sound for \(Int(wait)) s, restart \(self.silentRestarts), engine running: \(self.engine.isRunning), \(self.route)")
            if self.silentRestarts == 3, self.parked { return self.onAsleep() }
            if self.silentRestarts == 3 { self.onProblem("No sound from the microphone. Try “Use the iPhone microphone” in Settings") }
            self.again("No sound")
        }
        let c = NotificationCenter.default
        watchers = [
            c.addObserver(forName: .AVAudioEngineConfigurationChange, object: nil, queue: .main) { [weak self] n in
                guard let self, n.object as AnyObject? === self.engine, !self.engine.isRunning else { return }
                self.again("Headphones changed")
            },
            c.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { [weak self] _ in self?.again("Audio restarted") },
            c.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] n in
                guard let self, !self.inCall else { return }       // our own call
                let raw = n.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
                if raw == AVAudioSession.InterruptionType.ended.rawValue { self.interrupted = false; self.again("After the call"); self.onInterrupted() } else {
                    self.interrupted = true
                    self.onDiag("interrupted, \(self.mode)")
                    if self.running, !self.parked { self.onProblem("The microphone is used by a call or another app") }
                    self.onInterrupted()
                }
            },
        ]
    }

    private func again(_ why: String) {
        guard mode != .off else { return }
        onDiag("restart: \(why)")
        lastChunk = Date()
        do { try restart() } catch {
            onDiag("\(why): \(error)")
            if mode == .standby || parked { onAsleep() } else if silentRestarts == 0 { onProblem("\(why): \(error.localizedDescription)") }
        }
        // buffers scheduled before the restart are gone: report the speech as finished, not stuck
        if pending > 0 { generation += 1; pending = 0; finishIfDone() }
    }

    // MARK: speech and cues

    func speak(wav: Data) {
        guard let b = Self.buffer(wav: wav, format: out) else { return }
        ended = false
        pending += 1
        let g = generation
        player.scheduleBuffer(b, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            DispatchQueue.main.async {
                guard let self, self.generation == g else { return }
                self.pending -= 1; self.finishIfDone()
            }
        }
    }

    func speechEnd() { ended = true; finishIfDone() }

    private func finishIfDone() { if ended, pending == 0 { ended = false; onPlayed() } }

    func stopSpeech() {
        generation += 1; pending = 0; ended = false
        player.stop()
        if engine.isRunning { player.play() }
    }

    func beep(_ hz: Double, _ seconds: Double = 0.09, volume: Float = 0.2) {
        guard engine.isRunning, let b = AVAudioPCMBuffer(pcmFormat: out, frameCapacity: AVAudioFrameCount(24000 * seconds)) else { return }
        b.frameLength = b.frameCapacity
        let n = Int(b.frameLength), p = b.floatChannelData![0]
        for i in 0..<n { p[i] = Float(sin(2 * .pi * hz * Double(i) / 24000)) * volume * min(1, Float(min(i, n - i)) / 240) }
        cues.scheduleBuffer(b)
    }

    static func buffer(wav: Data, format: AVAudioFormat) -> AVAudioPCMBuffer? {
        guard let tag = wav.range(of: Data("data".utf8)), tag.upperBound + 4 <= wav.endIndex else { return nil }
        let pcm = Data(wav[(tag.upperBound + 4)...])
        let n = pcm.count / 2
        guard n > 0, let b = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(n)) else { return nil }
        b.frameLength = AVAudioFrameCount(n)
        pcm.withUnsafeBytes { raw in
            let s = raw.bindMemory(to: Int16.self), o = b.floatChannelData![0]
            for i in 0..<n { o[i] = Float(Int16(littleEndian: s[i])) / 32768 }
        }
        return b
    }
}
