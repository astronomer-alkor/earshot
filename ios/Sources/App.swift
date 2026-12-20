import QuickLook
import SwiftUI
import UniformTypeIdentifiers

@main struct EarshotApp: App {
    @StateObject private var client = Client.shared
    var body: some Scene {
        WindowGroup {
            MainView().environmentObject(client).onOpenURL { client.pair($0) }
            #if DEBUG
                .task { if let l = ProcessInfo.processInfo.environment["EARSHOT_PAIR"], let u = URL(string: l), let p = Pairing(u, local: true) { client.accept(p) } }
            #endif
        }
    }
}

struct MainView: View {
    @EnvironmentObject var c: Client
    @State private var settings = false
    @Environment(\.scenePhase) private var phase

    private var label: (String, String) {
        switch c.state {
        case "idle" where c.warming: ("Getting ready…", "wait for the double beep")
        case "stopped": ("Start", c.mButton ? "or double-press M" : "")
        case "off": ("Connecting to Mac…", "check Tailscale and that the Mac is awake")
        case "listening": ("Listening", c.mButton ? "pause to send, double-press M to end" : "pause to send")
        case "thinking": ("Thinking…", "tap to cancel")
        case "speaking": ("Speaking", "tap to interrupt")
        default: c.trigger ? ("Say “Claude”", "or tap here") : ("Tap to talk", c.mButton ? "" : "here or on the headphones")
        }
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 12) {
                ScrollViewReader { p in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 10) { ForEach(c.lines) { LineView(line: $0).id($0.id) } }.padding(.horizontal)
                    }
                    .onChange(of: c.lines.last?.id) { _, id in if let id { withAnimation { p.scrollTo(id, anchor: .bottom) } } }
                }
                if c.state != "stopped" { Text(c.route).font(.footnote).foregroundStyle(.secondary) }
                else if c.news, !c.url.isEmpty { Text(c.online ? "Claude will speak up when a session needs you" : "No connection to the Mac").font(.footnote).foregroundStyle(.secondary) }
                Button { c.press() } label: {
                    VStack(spacing: 4) { Text(label.0).font(.title2.bold()); if !label.1.isEmpty { Text(label.1).font(.subheadline).opacity(0.8) } }
                        .frame(maxWidth: .infinity, minHeight: 110)
                }
                .buttonStyle(.borderedProminent)
                .tint(c.state == "listening" ? .orange : .indigo)
                .padding(.horizontal)
                if c.state != "stopped" { Button("Stop", role: .destructive) { c.stop() } }
            }
            .padding(.bottom)
            .navigationTitle("Claude").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Settings", systemImage: "gearshape") { settings = true } }
            .onChange(of: phase, initial: true) { if phase == .active { c.arm() } }
            .sheet(isPresented: $settings) { SettingsView().environmentObject(c) }
            .onChange(of: c.pairing) { if c.pairing != nil { settings = false } }      // the question must not stay behind the sheet
            .alert("Pair with this Mac?", isPresented: .init { c.pairing != nil } set: { if !$0 { c.pairing = nil } }, presenting: c.pairing) { p in
                Button("Pair", role: c.replaced(by: p) == nil ? nil : .destructive) { c.accept(p) }
                Button("Cancel", role: .cancel) {}
            } message: { p in
                Text("\(p.host)\n\nEverything you say will go there. Agree only if you have just scanned the code on your own Mac and the page there shows this address."
                     + (c.replaced(by: p).map { "\n\nIt replaces \($0)." } ?? ""))
            }
        }
    }
}

struct LineView: View {
    let line: Client.Line
    var body: some View {
        switch line.kind {
        case "dim": Text(line.text).font(.footnote).foregroundStyle(.secondary)
        case "error": Text(line.text).foregroundStyle(.red)
        case "file": FileView(line: line)
        default:
            Text(line.text).textSelection(.enabled).padding(12)
                .background(line.kind == "user" ? Color.indigo.opacity(0.2) : Color(.secondarySystemBackground), in: .rect(cornerRadius: 14))
                .frame(maxWidth: .infinity, alignment: line.kind == "user" ? .trailing : .leading)
        }
    }
}

/// A picture is shown in the conversation, any other file as a row. A tap opens it, with zoom and sharing.
struct FileView: View {
    @EnvironmentObject var c: Client
    let line: Client.Line
    @State private var picture: UIImage?
    @State private var open: URL?

    var body: some View {
        Button {
            if let u = line.file?.local { open = u } else if line.file?.failed == true { c.download(line.id) }
        } label: {
            if let picture {
                Image(uiImage: picture).resizable().scaledToFit().frame(maxHeight: 420).clipShape(.rect(cornerRadius: 14))
            } else {
                HStack(spacing: 12) {
                    if line.file?.local == nil, line.file?.failed == false { ProgressView() } else { Image(systemName: line.file?.failed == true ? "arrow.clockwise" : "doc") }
                    VStack(alignment: .leading) {
                        Text(line.text).lineLimit(2).multilineTextAlignment(.leading)
                        Text(line.file?.failed == true ? "Not downloaded. Tap to retry" : Int64(line.file?.size ?? 0).formatted(.byteCount(style: .file)))
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
                .padding(12).background(Color(.secondarySystemBackground), in: .rect(cornerRadius: 14))
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(line.text)
        .frame(maxWidth: .infinity, alignment: .leading)
        .quickLookPreview($open)
        .task(id: line.file?.local) {
            guard let u = line.file?.local, UTType(filenameExtension: u.pathExtension)?.conforms(to: .image) == true else { return }
            picture = await UIImage(contentsOfFile: u.path)?.byPreparingThumbnail(ofSize: Self.fit(u))
        }
    }

    /// Pixels for the conversation: a full-size photo would take a lot of memory.
    private static func fit(_ u: URL) -> CGSize {
        let s = UIImage(contentsOfFile: u.path)?.size ?? .init(width: 1, height: 1)
        let k = min(1, 1400 / max(s.width, s.height))
        return CGSize(width: s.width * k, height: s.height * k)
    }
}

struct SettingsView: View {
    @EnvironmentObject var c: Client
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Picker("Voice", selection: c.$voice) { ForEach(c.voices.isEmpty ? [c.voice] : c.voices, id: \.self) { Text($0) } }
                    Button("Play sample", action: c.testVoice).disabled(c.state != "idle")
                }
                Section {
                    Toggle("Start on the word “Claude”", isOn: c.$trigger)
                    Toggle("Send only after “отправляй”", isOn: c.$stopWord)
                    VStack(alignment: .leading) {
                        Text("Pause before sending: \(c.silence, specifier: "%.1f") s")
                        Slider(value: c.$silence, in: 0.6...3, step: 0.1)
                    }
                }
                Section {
                    Toggle("Talk over music, without calls", isOn: c.$keepMic)
                } footer: {
                    Text("While the headphones are on, the iPhone’s microphone stays open (orange dot), and the music only gets quieter when you talk. The sound goes to the Mac only during a conversation. Off: the conversation looks like a call and stops the music.")
                }
                Section {
                    Toggle("Use the iPhone microphone", isOn: c.$phoneMic)
                    Toggle("Keep music playing", isOn: c.$mix)
                    Toggle("Start and end with double-press M", isOn: c.$mStart)
                } footer: {
                    Text("With the iPhone microphone the headphones play in full quality, but it hears you worse from a pocket. While music keeps playing, the headphone button controls the music, not the conversation.")
                }
                Section {
                    Toggle("Speak up when a session needs me", isOn: c.$news)
                } footer: {
                    Text("When a session finishes or asks something and you are away from the Mac, Claude tells you over the music and listens to your answer. Works with headphones on while the app is open in the background.")
                }
                Section { Button("New conversation", action: c.newThread) }
            }
            .navigationTitle("Settings").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Done") { dismiss() } }
            .onChange(of: [c.voice, "\(c.silence)", "\(c.trigger)", "\(c.stopWord)"]) { c.settingsChanged() }
            .onChange(of: c.keepMic) { c.keepMicChanged() }
            .onChange(of: [c.mStart, c.news]) { c.waitingChanged() }
            .onChange(of: [c.phoneMic, c.mix]) { c.settingsChanged(audioToo: true) }
        }
    }
}
