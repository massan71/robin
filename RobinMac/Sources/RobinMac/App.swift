import SwiftUI
import AppKit

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) {
        Backend.shared.stopAll()
    }
}

@main
struct RobinApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var backend = Backend.shared

    var body: some Scene {
        Window("Robin", id: "main") {
            ContentView()
                .environmentObject(backend)
                .frame(minWidth: 900, minHeight: 600)
                .task { backend.startIfNeeded() }
        }
        .defaultSize(width: 1280, height: 860)
        // The sidebar names Robin already; the bar holds only the status and tools.
        .windowToolbarStyle(.unified(showsTitle: false))
        .commands {
            CommandGroup(after: .toolbar) {
                Button("Reload Page") { backend.reloadToken = UUID() }
                    .keyboardShortcut("r", modifiers: .command)
                    .disabled(backend.url == nil)
                Divider()
                Button("Show Log") { backend.showLog.toggle() }
                    .keyboardShortcut("l", modifiers: [.command, .option])
            }
            CommandMenu("Robin") {
                Button("Restart Robin") { backend.restartRobin() }
                    .keyboardShortcut("r", modifiers: [.command, .shift])
                Button("Show Investigations in Finder") {
                    NSWorkspace.shared.activateFileViewerSelecting([Paths.investigations])
                }
                Button("Show Data Folder in Finder") {
                    NSWorkspace.shared.activateFileViewerSelecting([Paths.support])
                }
                Divider()
                Button("Reinstall Python Environment…") { backend.reinstallPython() }
            }
        }

        Settings {
            SettingsView()
                .environmentObject(backend)
        }
    }
}
