import AppIntents

/// For an automation in Shortcuts: “when the headphones connect, get Claude ready”. Runs without opening the app.
/// AudioRecordingIntent: iOS lets only such an intent open the microphone in the background, and demands a plaque
/// (Live Activity) for it. LiveActivityIntent: without it iOS refuses to show the plaque from the background.
struct WakeClaude: AudioRecordingIntent, LiveActivityIntent {
    static let title: LocalizedStringResource = "Get Claude Ready"
    static let description = IntentDescription("Connects to the Mac and the M button without opening the app.")

    /// Never brings the app to the screen.
    @available(iOS 26.0, *) static var supportedModes: IntentModes { .background }

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<Bool> {
        .result(value: await Client.shared.wake())
    }
}

struct ClaudeShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: WakeClaude(), phrases: ["Get \(.applicationName) ready"], shortTitle: "Get Claude Ready", systemImageName: "headphones")
    }
}
