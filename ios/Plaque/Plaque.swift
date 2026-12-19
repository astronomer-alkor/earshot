import SwiftUI
import WidgetKit

@main struct Plaque: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: MicAttributes.self) { _ in
            Label("Claude is ready. Double-press M", systemImage: "mic.fill").font(.subheadline).padding()
        } dynamicIsland: { _ in
            DynamicIsland {
                DynamicIslandExpandedRegion(.center) { Label("Claude is ready. Double-press M", systemImage: "mic.fill").font(.subheadline) }
            } compactLeading: { Image(systemName: "mic.fill") } compactTrailing: { Text("Claude").font(.caption2) } minimal: { Image(systemName: "mic.fill") }
        }
    }
}
