import ActivityKit
import AVFoundation
import MediaPlayer
import SwiftUI

/// The conversation as the phone sees it. All decisions (when a phrase ends, the word “Claude”) are made by server.py.
@MainActor final class Client: ObservableObject {
    static let shared = Client()
    struct Line: Identifiable { let id = UUID(); let kind: String; let text: String; var file: RemoteFile? }
    /// A picture or a file from Claude. It is saved in Documents, so the Files app shows it too.
    struct RemoteFile {
        let id: String, size: Int
        var local: URL?
        var failed = false
    }

    @Published var state = "stopped"     // stopped | off | idle | listening | thinking | speaking
    @Published var lines: [Line] = []
    @Published var voices: [String] = []
    @Published var route = ""
    @Published var mButton = false       // the headphones' M button is connected
    @Published var online = false        // connected to the Mac, also between conversations
    @Published var warming = false       // the headset cuts words for a few seconds after its microphone opens
    @Published var pairing: Pairing?     // an opened link that waits for the user's answer
    @AppStorage("url") var url = ""
    @AppStorage("voice") var voice = "eugene"
    @AppStorage("silence") var silence = 1.2
    @AppStorage("trigger") var trigger = true
    @AppStorage("stop_word") var stopWord = false
    @AppStorage("phone_mic") var phoneMic = false
    @AppStorage("mix") var mix = false
    @AppStorage("m_start") var mStart = true     // M opens the microphone even before Start
    @AppStorage("keep_mic") var keepMic = true   // the iPhone's microphone beside the music instead of a call
    @AppStorage("news") var news = true          // Claude speaks up by itself when a session needs the user

    #if DEBUG
    static let debug = true
    #else
    static let debug = false
    #endif
    private let audio = Audio()
    private let button = MButton()
    private let call = Call()
    private var listenWhenReady = false  // started with M: go straight to listening, without the name
    private var endAfterSpeech = false
    /// Music was stopped for this conversation: give it back as soon as both are silent, or Claude thinks for long.
    private var brief = false
    private var rung = false             // Claude starts; until the headphones are ready the Mac must not speak
    private var gotSound = false
    private var thinking = 0
    private var sleepy = 0
    private var ringLater = false        // a ring came while the last call was closing
    private var hadMusic = false
    private lazy var others = OtherCalls { [weak self] in self?.call.mine ?? [] }
    private var overMusic = false        // this conversation uses the iPhone's microphone, the music only gets quieter
    private var micRests = false         // closed after long silence, until the app is opened or the headphones return
    private var hadHeadphones = false
    private var lastUse = Date()
    private var minutes = 0
    private var opened = Date.distantPast
    private var plaque: Activity<MicAttributes>?
    private var waking = false                                  // the shortcut is running
    private var socket: URLSessionWebSocketTask?
    private var retry = 0
    private var diags: [String] = []
    private var warmUp = 0
    private var tick: Timer?
    private var paired: Bool { !url.isEmpty && Keychain.token != nil }
    private var waits: Bool { paired && (mStart || news) }       // stays alive between conversations

    init() {
        audio.onChunk = { [weak self] d in MainActor.assumeIsolated { self?.send(audio: d) } }
        audio.onPlayed = { [weak self] in MainActor.assumeIsolated { self?.played() } }
        audio.onProblem = { [weak self] t in MainActor.assumeIsolated { self?.add("error", t) } }
        audio.onDiag = { [weak self] t in MainActor.assumeIsolated { self?.diag(t) } }
        audio.onLive = { [weak self] headset in MainActor.assumeIsolated { self?.live(headset) } }
        button.onPress = { [weak self] in self?.press(button: true) }
        call.onActive = { [weak self] in self?.open(inCall: true) }
        call.onEnd = { [weak self] in self?.hungUp() }
        call.onClosed = { [weak self] in self?.callClosed() }
        call.onDiag = { [weak self] t in self?.diag(t) }
        button.onReady = { [weak self] on in self?.mButton = on; if on { self?.woken() } }
        audio.onAsleep = { [weak self] in MainActor.assumeIsolated { self?.micLost() } }
        audio.onInterrupted = { [weak self] in MainActor.assumeIsolated { self?.sendConfig() } }
        others.onChange = { [weak self] in self?.othersChanged() }
        UIDevice.current.isBatteryMonitoringEnabled = true
        Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in MainActor.assumeIsolated { self?.minute() } }
        button.onDiag = { [weak self] t in self?.diag(t) }
        let c = MPRemoteCommandCenter.shared()
        for cmd in [c.playCommand, c.pauseCommand, c.togglePlayPauseCommand] {
            cmd.addTarget { [weak self] _ in
                DispatchQueue.main.async { MainActor.assumeIsolated { self?.press() } }
                return .success
            }
        }
        // started by iOS in the background (the headphones appeared, or a shortcut ran): nobody opens a window
        DispatchQueue.main.async { MainActor.assumeIsolated { self.arm() } }
        NotificationCenter.default.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.routeChanged() }
        }
    }

    // MARK: user actions

    /// A link was opened. It may come from any page or message, so the user decides, see `accept`.
    func pair(_ link: URL) {
        guard let p = Pairing(link, local: Self.debug) else { return add("error", "This code is not valid") }
        guard let asked = pairing else { pairing = p; return }
        if p == asked { return }
        // one of the two may be a stranger's: the address must not change under the user's finger
        pairing = nil
        add("error", "Two different codes were opened, so neither was used. Scan the code on your Mac again")
    }

    /// The address of the paired Mac, when `p` would replace it with another one.
    func replaced(by p: Pairing) -> String? {
        guard paired, let now = URL(string: url).flatMap(Pairing.host), now != p.host else { return nil }
        return now
    }

    func accept(_ p: Pairing) {
        Keychain.token = p.token
        guard Keychain.token == p.token else { return add("error", "The key was not saved, scan the code again") }
        url = p.url
        add("dim", "iPhone paired with \(p.host)")
        retry = 0
        reconnect()                     // also drops the old Mac's connection, which may be open between conversations
        if state == "stopped" { start() }
    }

    private var onScreen: Bool { UIApplication.shared.applicationState != .background }

    /// The app is on screen: connect the M button and the Mac, and get ready to talk from the pocket.
    func arm() {
        guard waits, state == "stopped", !call.busy else { return }
        if mStart { button.start(headphones: audio.headset ?? "") } else { button.stop() }
        micRests = onScreen ? false : micRests; lastUse = Date()
        if AVAudioApplication.shared.recordPermission == .granted, withHeadphones { standby() }
        if socket == nil { connect() } else { sendConfig() }
    }

    /// Between conversations. With headphones on, the iPhone's microphone stays open beside the music (its sound goes
    /// nowhere until a conversation starts): from the background iOS opens a microphone only for a call.
    private func standby() {
        sleepy += 1
        audio.parked = true
        if audio.ready, mayKeepMic { audio.stopSpeech(); audio.duck(false); return }
        if mayKeepMic, Date().timeIntervalSince(opened) < 1.5 { return }        // opening right now
        if openMic() { return }
        light(false)
        let n = sleepy
        var silent = false
        do { try audio.standby(); silent = true } catch { diag("standby: \(error)") }
        if silent, !mayKeepMic { return }
        // iOS gives about 30 s before it puts the silent app to sleep
        if !silent { awake(for: 28) }
        Task {
            for wait in [2.0, 4, 8, 12] {
                try? await Task.sleep(for: .seconds(wait))
                guard n == sleepy, state == "stopped", !call.busy, !others.on else { return }
                if openMic() { return }
                do { try audio.standby(); if !silent { silent = true; diag("standby is back") } } catch { diag("standby again: \(error)") }
            }
            diag("the microphone stays closed, M will work as a call")
        }
    }

    private func openMic() -> Bool {
        guard mayKeepMic else { return false }
        do { try audio.start(phoneMic: true, mix: true); opened = Date(); diag("microphone is ready, \(onScreen ? "on screen" : "in background"), \(audio.route)"); return true }
        catch { diag("microphone: \(error)"); return false }
    }

    private var withHeadphones: Bool { audio.headset != nil || Self.debug }
    private var mayKeepMic: Bool { keepMic && !micRests && withHeadphones && !others.on && !audio.interrupted }

    /// The app was asleep: the headphones' Bluetooth link or the shortcut woke it. Become reachable again.
    private func woken() {
        guard waits, state == "stopped", !call.busy, AVAudioApplication.shared.recordPermission == .granted else { return }
        awake(for: 25)
        Task {
            for _ in 0..<40 where !withHeadphones { try? await Task.sleep(for: .milliseconds(500)) }     // the sound link comes after the LE one
            guard withHeadphones, state == "stopped", !call.busy, !others.on else { return }
            if !audio.alive { diag("woken"); standby() }
        }
        guard let s = socket else { return connect() }
        Task { if await !alive(s, within: 4), s === socket { reconnect() } }
    }

    private func awake(for s: Double) {
        var nap = UIBackgroundTaskIdentifier.invalid
        let finish = { if nap != .invalid { UIApplication.shared.endBackgroundTask(nap); nap = .invalid } }
        nap = UIApplication.shared.beginBackgroundTask { finish() }
        Task { try? await Task.sleep(for: .seconds(s)); finish() }
    }

    /// Without headphones there is nobody to talk to: close everything and let the app sleep. They may only be reconnecting, so wait.
    private func leaveWithoutHeadphones() {
        guard !withHeadphones else { return }
        Task {
            try? await Task.sleep(for: .seconds(20))
            guard !withHeadphones, state == "stopped", !call.busy, audio.alive else { return }
            diag("no headphones, microphone closed")
            sleepy += 1; audio.stop(); light(false)
        }
    }

    /// Once a minute while the app is awake.
    private func minute() {
        minutes += 1
        if minutes % 15 == 1 {
            diag("battery \(Int(UIDevice.current.batteryLevel * 100))%, \(UIDevice.current.batteryState == .unplugged ? "unplugged" : "charging"), microphone \(audio.ready ? "open" : "closed"), music \(audio.othersPlay)")
        }
        guard state == "stopped", !call.busy, !others.on else { return }
        if audio.othersPlay { lastUse = Date() }
        if audio.ready, Date().timeIntervalSince(lastUse) > 2 * 3600 {
            diag("2 hours without music and talk, microphone closed")
            micRests = true; standby()
        }
    }

    private func othersChanged() {
        diag("another call: \(others.on ? "on" : "over")")
        if others.on {
            if state != "stopped" { stop("another call") }
            return sendConfig()
        }
        micRests = false
        Task {
            try? await Task.sleep(for: .seconds(2))
            guard !others.on else { return }
            if state == "stopped", !call.busy, waits, !audio.ready { standby() }
            sendConfig()
            if ringLater { ringLater = false; ring() }
        }
    }

    /// The plaque on the lock screen: iOS demands it for a microphone opened by a shortcut.
    private func light(_ on: Bool) {
        if on {
            if plaque?.activityState == .active { return }
            plaque = Activity<MicAttributes>.activities.first { $0.activityState == .active }      // left by the previous run of the app
            if plaque != nil { return }
            do { plaque = try Activity.request(attributes: MicAttributes(), content: .init(state: .init(), staleDate: nil)); diag("plaque is on") } catch { diag("plaque: \(error)") }
        } else if !waking {
            plaque = nil
            for p in Activity<MicAttributes>.activities { Task { await p.end(nil, dismissalPolicy: .immediate) } }
        }
    }

    /// The Mac has something to say: a late answer, or news from another session.
    private func ring() {
        diag("ring: \(state), \(onScreen ? "on screen" : "in background"), music \(audio.othersPlay), \(audio.headset ?? "no headphones")")
        if state == "stopped", call.busy || others.on || audio.interrupted { ringLater = true; return }
        guard state == "stopped", withHeadphones else { return }
        rung = true; brief = true; listenWhenReady = false
        begin()
    }

    /// With music on, iOS lets an app in the background take the sound only as a call.
    private func begin() {
        hadMusic = audio.othersPlay
        if !onScreen, audio.othersPlay, !audio.ready { asCall() } else { open(inCall: false) }
    }

    private func asCall() {
        guard !call.busy else { return }
        audio.inCall = true
        call.begin()
    }

    private func hungUp() {
        if state != "stopped" { stop("hung up") } else if rung { send(["type": "declined"]) }
    }

    /// The open microphone or the silent playback broke and could not be restarted.
    private func micLost() {
        guard state == "stopped", !call.busy, !others.on, waits else { return }
        if audio.ready || audio.interrupted { return }
        micRests = audio.alive; standby()           // alive but deaf: do without the microphone
        leaveWithoutHeadphones()
    }

    func keepMicChanged() {
        micRests = false
        if state == "stopped", !call.busy, waits, withHeadphones { standby() }
    }

    private func callClosed() {
        audio.inCall = false
        if state == "stopped" { rest(); checkMusic() }
        if ringLater { ringLater = false; ring() }
    }

    private func checkMusic() {
        guard hadMusic else { return }
        Task { try? await Task.sleep(for: .seconds(4)); if state == "stopped", !call.busy { diag("music after the conversation: \(audio.othersPlay ? "plays" : "silent")") } }
    }

    /// For the shortcut: wake up without a window; true when the Mac answers.
    func wake() async -> Bool {
        diag("woken by a shortcut, \(audio.headset ?? "no headphones")")
        guard paired, waits, !waking else { return false }
        waking = true
        light(true)                                             // first: without it iOS lets no microphone in
        micRests = false; lastUse = Date()
        if socket == nil { connect() }
        for _ in 0..<20 where !withHeadphones { try? await Task.sleep(for: .milliseconds(500)) }
        if mStart, !mButton { button.start(headphones: audio.headset ?? "") }
        // the first tries may be refused while the headphones are still connecting
        for _ in 0..<8 where withHeadphones && state == "stopped" && !call.busy && !others.on && !audio.ready {
            if Date().timeIntervalSince(opened) > 1.5 { standby() }
            try? await Task.sleep(for: .seconds(1))
        }
        for _ in 0..<16 where !online { try? await Task.sleep(for: .milliseconds(250)) }
        let ready = audio.ready
        diag("shortcut is done: microphone \(ready ? "open" : "closed"), plaque \(plaque != nil), online \(online)")
        waking = false
        // iOS kills an app whose recording shortcut ends with sound on and no plaque
        if plaque == nil, state == "stopped", !call.busy { sleepy += 1; audio.stop() }
        if !ready { awake(for: 20) }
        Task {
            try? await Task.sleep(for: .seconds(1.5))
            guard state == "stopped", !call.busy else { return }
            if !withHeadphones { sleepy += 1; audio.stop(); light(false) } else if !audio.ready { standby() }
        }
        return online
    }

    /// Between conversations: alive and silent, or off.
    private func rest() {
        if waits { standby(); leaveWithoutHeadphones() } else { audio.stop(); light(false); button.stop() }
    }

    func start(button: Bool = false) {
        guard paired else { return add("error", "Pair with the Mac first: open localhost:8737/pair on it and scan the code with the camera") }
        if call.busy { return }
        if others.on { return diag("M or Start during another call, ignored") }
        listenWhenReady = button; rung = false
        brief = button && (audio.othersPlay || keepMic)
        Task {
            guard await AVAudioApplication.requestRecordPermission() else { return add("error", "Allow the microphone in Settings") }
            begin()
        }
    }

    private func open(inCall: Bool) {
        guard state == "stopped" else { return }
        let where_ = "\(onScreen ? "on screen" : "in background")\(inCall ? ", as a call" : "")"
        let ready = audio.ready
        overMusic = ready || keepMic && !inCall && withHeadphones
        do { if !ready { try audio.start(phoneMic: overMusic || phoneMic, mix: overMusic || mix) } } catch {
            diag("start \(where_) failed: \(error)")
            // iOS refused the microphone to an app in the background; a call is allowed to have it
            if !inCall, !onScreen { return asCall() }
            call.end()
            return add("error", error.localizedDescription)
        }
        diag("started \(where_)\(ready ? ", at once" : "")")
        audio.parked = false; lastUse = Date()
        warming = !ready; endAfterSpeech = false; gotSound = ready
        if listenWhenReady || rung { audio.duck(true) }
        if ready, rung { Task { try? await Task.sleep(for: .milliseconds(500)); speakNow() } }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = [MPMediaItemPropertyTitle: "Talking to Claude", MPNowPlayingInfoPropertyPlaybackRate: 1]
        state = "off"
        if let s = socket, online {
            sendConfig()
            Task { if await !alive(s, within: 4), s === socket { reconnect() } }
        } else { socket?.cancel(); socket = nil; connect() }
        routeChanged()
        if listenWhenReady { audio.beep(520) }
        let n = warmUp
        Task {
            try? await Task.sleep(for: .seconds(5))
            guard n == warmUp, state != "stopped", !gotSound else { return }
            diag("no sound 5 s after the start")
            // a start in the background can look fine and stay deaf
            if !inCall, !onScreen { setState("stopped"); warmUp += 1; sendConfig(); audio.stop(); asCall() } else { speakNow() }
        }
    }

    /// After a ring: the headphones have switched, so the first word will not be lost.
    private func speakNow() {
        guard rung, state != "stopped" else { return }
        rung = false
        sendConfig()
    }

    private func played() {
        send(["type": "played"])
        guard endAfterSpeech else { return }
        endAfterSpeech = false
        Task { try? await Task.sleep(for: .milliseconds(400)); stop("goodbye") }
    }

    private func routeChanged() {
        route = audio.route
        if state != "stopped" || mStart, paired, let n = audio.headset { button.start(headphones: n) }
        if withHeadphones != hadHeadphones {
            hadHeadphones = withHeadphones
            if state == "stopped", !call.busy, waits {
                if hadHeadphones { micRests = false; if !audio.ready, AVAudioApplication.shared.recordPermission == .granted { standby() } } else { leaveWithoutHeadphones() }
            }
        }
        if online { sendConfig() }
    }

    /// The Marshall swallowed most of a phrase said 2 s after the start, and none said after 7 s.
    private func live(_ headset: Bool) {
        warmUp += 1; gotSound = true
        let n = warmUp
        warming = headset
        if rung { Task { try? await Task.sleep(for: .seconds(headset ? 1.2 : 0.2)); if n == warmUp { speakNow() } } }
        guard headset else { return listenIfReady() }
        Task {
            try? await Task.sleep(for: .seconds(4))
            guard n == warmUp, state != "stopped" else { return }
            warming = false
            if listenWhenReady { listenIfReady() } else if state == "idle" { audio.beep(660); try? await Task.sleep(for: .milliseconds(140)); audio.beep(880) }
        }
    }

    /// After a start with M: both the microphone and the Mac are ready, so listen at once.
    private func listenIfReady() {
        guard listenWhenReady, !warming, state == "idle" else { return }
        listenWhenReady = false
        send(["type": "press"])
    }

    func stop(_ why: String = "Stop button", waits more: Bool = false) {
        guard state != "stopped" else { return }
        diag("closed while \(state): \(why)")
        warmUp += 1; warming = false; listenWhenReady = false; endAfterSpeech = false; rung = false; brief = false; lastUse = Date()
        setState("stopped")
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        if waits { sendConfig(more) } else { socket?.cancel(with: .goingAway, reason: nil); socket = nil; online = false }
        // the app must not fall asleep between the call's sound and its own
        awake(for: 6)
        if call.busy { audio.stop(); call.end() } else { rest(); audio.beep(330, 0.25); checkMusic() }
    }

    func press(button: Bool = false) {
        if state == "stopped" { start(button: button) } else if button {
            // M twice starts, M twice ends. While it is still starting, a second press only means that nothing is heard yet
            if warming { return }
            send(["type": "enough"]); stop("M button")
        } else { endAfterSpeech = false; send(["type": "press"]) }
    }

    func waitingChanged() {
        guard state == "stopped" else { return sendConfig() }
        if waits { arm() } else { rest(); socket?.cancel(with: .goingAway, reason: nil); socket = nil; online = false }
    }

    func settingsChanged(audioToo: Bool = false) {
        sendConfig()
        guard audioToo, state != "stopped" else { return }
        do { try audio.start(phoneMic: overMusic || phoneMic, mix: overMusic || mix) } catch { add("error", error.localizedDescription) }
        route = audio.route
    }

    func testVoice() { send(["type": "voice_test"]) }
    func newThread() { send(["type": "new_thread"]); add("dim", "The next phrase starts a new thread") }

    // MARK: connection

    private func connect() {
        guard state != "stopped" || waits, let u = URL(string: url), let token = Keychain.token else { return }
        var r = URLRequest(url: u, timeoutInterval: 15)
        r.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        let s = URLSession.shared.webSocketTask(with: r)
        s.maximumMessageSize = 16 << 20
        socket = s
        s.resume()
        receive(s)
        ping(s)
    }

    private func reconnect() {
        socket?.cancel(); socket = nil; online = false
        guard state != "stopped" || waits else { return }
        if state != "off", state != "stopped" { setState("off"); audio.beep(200, 0.35) }
        retry += 1
        let wait = state == "stopped" && retry > 6 ? 45 : min(15, pow(2, Double(min(retry, 4))) / 2)
        Task { try? await Task.sleep(for: .seconds(wait)); if socket == nil { connect() } }
    }

    private func ping(_ s: URLSessionWebSocketTask) {
        Task {
            while s === socket {
                try? await Task.sleep(for: .seconds(state == "stopped" ? 30 : 10))
                guard s === socket else { return }
                if await !alive(s, within: 8), s === socket { reconnect() }
            }
        }
    }

    /// A dead mobile connection does not report itself: no pong in time means it is gone.
    private func alive(_ s: URLSessionWebSocketTask, within: Double) async -> Bool {
        await withCheckedContinuation { c in
            let once = Once()
            s.sendPing { e in if once.first() { c.resume(returning: e == nil) } }
            DispatchQueue.global().asyncAfter(deadline: .now() + within) { if once.first() { c.resume(returning: false) } }
        }
    }

    private func receive(_ s: URLSessionWebSocketTask) {
        Task {
            do {
                while s === socket {
                    let m = try await s.receive()
                    guard s === socket else { return }      // paired with another Mac meanwhile
                    switch m {
                    case .data(let d): if state == "speaking" { audio.speak(wav: d) }
                    case .string(let t): handle((try? JSONSerialization.jsonObject(with: Data(t.utf8))) as? [String: Any] ?? [:])
                    @unknown default: break
                    }
                }
            } catch {
                guard s === socket else { return }
                if (s.response as? HTTPURLResponse)?.statusCode == 403 { add("error", "The Mac did not recognize this iPhone: scan the code again") }
                reconnect()
            }
        }
    }

    private func handle(_ d: [String: Any]) {
        let text = d["text"] as? String ?? ""
        switch d["type"] as? String {
        case "hello": retry = 0; online = true; voices = d["voices"] as? [String] ?? []; sendConfig(); flushDiags()
        case "ring": ring()
        case "state":
            guard state != "stopped" else { break }
            let s = d["state"] as? String ?? "idle"
            if s == "idle", brief, !listenWhenReady, !rung { return stop("both are silent") }      // both are silent: the music goes on
            if s == "idle", rung { break }
            setState(s); listenIfReady()
        case "user": add("user", text)
        case "reply": add("reply", text)
        case "file":
            guard let id = d["id"] as? String, let name = d["name"] as? String,
                  !lines.contains(where: { $0.file?.id == id }) else { return }      // a repeated reply
            let line = Line(kind: "file", text: name, file: RemoteFile(id: id, size: d["size"] as? Int ?? 0))
            lines.append(line)
            download(line.id)
        case "error": add("error", text); audio.beep(180, 0.3)
        case "heard": if d["trigger"] as? Bool == true { add("dim", "Heard “Claude”") }
        case "timing":
            if let t = d["total"] as? Double, let s = d["silence"] as? Double { add("dim", String(format: "Reply in %.1f s", t + s)) }
        case "speech_end": endAfterSpeech = d["end"] as? Bool == true; audio.speechEnd()
        default: break
        }
    }

    func download(_ line: UUID) {
        guard let l = lines.first(where: { $0.id == line }), let f = l.file, let token = Keychain.token,
              var c = URLComponents(string: url) else { return }
        c.scheme = c.scheme == "wss" ? "https" : "http"
        c.path = "/file/\(f.id)"
        var r = URLRequest(url: c.url!, timeoutInterval: 30)
        r.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        update(line) { $0.failed = false }
        Task {
            for attempt in 0..<4 {
                if attempt > 0 { try? await Task.sleep(for: .seconds(Double(attempt) * 3)) }
                guard let (tmp, res) = try? await URLSession.shared.download(for: r),
                      (res as? HTTPURLResponse)?.statusCode == 200 else { continue }
                if let u = try? Self.keep(tmp, name: l.text) { return update(line) { $0.local = u } }
            }
            update(line) { $0.failed = true }
        }
    }

    private func update(_ line: UUID, _ change: (inout RemoteFile) -> Void) {
        guard let i = lines.firstIndex(where: { $0.id == line }), lines[i].file != nil else { return }
        change(&lines[i].file!)
    }

    private static func keep(_ tmp: URL, name: String) throws -> URL {
        let dir = URL.documentsDirectory, base = URL(filePath: name)
        var to = dir.appending(path: name), n = 2
        while FileManager.default.fileExists(atPath: to.path) {
            let ext = base.pathExtension
            to = dir.appending(path: base.deletingPathExtension().lastPathComponent + " \(n)" + (ext.isEmpty ? "" : ".\(ext)")); n += 1
        }
        try FileManager.default.moveItem(at: tmp, to: to)
        return to
    }

    private func setState(_ s: String) {
        let old = state
        state = s
        if s != "speaking" { audio.stopSpeech() }
        tick?.invalidate(); tick = nil
        switch s {
        case "listening": audio.duck(true); audio.beep(880)
        case "speaking": audio.duck(true)
        case "idle": if !listenWhenReady { audio.duck(false) }; if old != "off" { audio.beep(330, 0.15) }
        case "thinking":
            audio.beep(520)
            tick = .scheduledTimer(withTimeInterval: 2.5, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.audio.beep(300, 0.06, volume: 0.08) }
            }
            thinking += 1
            let n = thinking
            if overMusic {
                Task { try? await Task.sleep(for: .seconds(4)); if n == thinking, state == "thinking" { audio.duck(false) } }
                break
            }
            guard brief, waits else { break }
            Task {
                try? await Task.sleep(for: .seconds(15))
                guard n == thinking, state == "thinking" else { return }
                add("dim", "Music is back. Claude will speak up when the answer is ready")
                stop("long answer", waits: true)
            }
        default: break
        }
    }

    private func send(audio d: Data) {
        guard state == "listening" || (state == "idle" && trigger) else { return }
        socket?.send(.data(d)) { _ in }
    }

    private func send(_ d: [String: Any]) {
        guard let j = try? JSONSerialization.data(withJSONObject: d) else { return }
        socket?.send(.string(String(decoding: j, as: UTF8.self))) { _ in }
    }

    /// Microphone trouble goes to the server's log; kept until there is a connection.
    private func diag(_ t: String) { diags.append(t); if diags.count > 30 { diags.removeFirst() }; if online { flushDiags() } }
    private func flushDiags() { diags.forEach { send(["type": "diag", "text": $0]) }; diags = [] }

    private func sendConfig(_ more: Bool = false) {
        send(["type": "config", "voice": voice, "silence": silence, "trigger": trigger, "stop_word": stopWord,
              "live": state != "stopped" && !rung, "waits": more, "news": news && withHeadphones && !others.on && !audio.interrupted])
    }

    private func add(_ kind: String, _ text: String) {
        lines.append(Line(kind: kind, text: text))
        if lines.count > 200 { lines.removeFirst(50) }
    }
}

final class Once: @unchecked Sendable {
    private let lock = NSLock(); private var done = false
    func first() -> Bool { lock.lock(); defer { lock.unlock(); done = true }; return !done }
}

/// The key to the Mac. Readable after the first unlock, so reconnecting works with the screen locked.
enum Keychain {
    private static let q: [CFString: Any] = [kSecClass: kSecClassGenericPassword, kSecAttrService: "earshot", kSecAttrAccount: "token"]
    static var token: String? {
        get {
            var r: CFTypeRef?
            guard SecItemCopyMatching(q.merging([kSecReturnData: true]) { $1 } as CFDictionary, &r) == errSecSuccess, let d = r as? Data else { return nil }
            return String(decoding: d, as: UTF8.self)
        }
        set {
            SecItemDelete(q as CFDictionary)
            guard let v = newValue else { return }
            SecItemAdd(q.merging([kSecValueData: Data(v.utf8), kSecAttrAccessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]) { $1 } as CFDictionary, nil)
        }
    }
}
