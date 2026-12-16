import SwiftUI

struct ContentView: View {
    @EnvironmentObject var backend: Backend
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        VStack(spacing: 0) {
            if backend.phase == .ready, let url = backend.url {
                WebView(url: url, reloadToken: backend.reloadToken)
            } else {
                StatusView()
            }
            if backend.showLog {
                Divider()
                LogView().frame(height: 220)
            }
        }
        .background(Color.black)
        .onChange(of: backend.wantsSettings) { _, want in
            if want { backend.wantsSettings = false; openSettings() }
        }
        .toolbar {
            ToolbarItem(placement: .status) { StatusBadge() }
            ToolbarItemGroup(placement: .primaryAction) {
                Button { backend.reloadToken = UUID() } label: { Label("Reload", systemImage: "arrow.clockwise") }
                    .disabled(backend.url == nil)
                    .help("Reload page")
                Button { backend.showLog.toggle() } label: { Label("Log", systemImage: "text.alignleft") }
                    .help("Show or hide the log")
                SettingsLink { Label("Settings", systemImage: "gearshape") }
                    .help("API keys and settings")
            }
        }
    }
}

struct StatusBadge: View {
    @EnvironmentObject var backend: Backend
    var body: some View {
        HStack(spacing: 6) {
            Circle().fill(color).frame(width: 8, height: 8)
            Text(text).font(.callout).foregroundStyle(.secondary)
        }
    }
    private var color: Color {
        switch backend.phase {
        case .ready: return backend.torVerified == true ? .green : .yellow
        case .failed, .needsTools: return .red
        default: return .orange
        }
    }
    private var text: String {
        switch backend.phase {
        case .ready:
            let tor = backend.usingExternalTor ? "system Tor" : "Tor"
            return backend.torVerified == true ? "\(tor) verified" : "\(tor) not verified"
        case .bootstrapping(let p): return "Tor \(p)%"
        case .failed: return "Stopped"
        case .needsTools: return "Setup needed"
        default: return "Starting…"
        }
    }
}

struct StatusView: View {
    @EnvironmentObject var backend: Backend

    var body: some View {
        VStack(spacing: 18) {
            if let logo = NSImage(named: "AppIcon") ?? NSApp.applicationIconImage {
                Image(nsImage: logo).resizable().frame(width: 96, height: 96)
            }
            Text("Robin").font(.largeTitle.bold())
            Text("AI-powered dark web OSINT").foregroundStyle(.secondary)

            Group {
                switch backend.phase {
                case .idle:
                    ProgressView()
                case .needsTools(let missing):
                    needsTools(missing)
                case .installingTools:
                    step("Installing tools with Homebrew…")
                case .preparing(let msg):
                    step(msg)
                case .bootstrapping(let pct):
                    VStack(spacing: 8) {
                        ProgressView(value: Double(pct), total: 100).frame(width: 280)
                        Text("Connecting to Tor… \(pct)%").foregroundStyle(.secondary)
                    }
                case .startingRobin:
                    step("Starting Robin…")
                case .ready:
                    EmptyView()
                case .failed(let msg):
                    VStack(spacing: 12) {
                        Label(msg, systemImage: "exclamationmark.triangle.fill")
                            .foregroundStyle(.red).multilineTextAlignment(.center).frame(maxWidth: 460)
                        HStack {
                            Button("Show Log") { backend.showLog = true }
                            Button("Try Again") { backend.retry() }.keyboardShortcut(.defaultAction)
                        }
                    }
                }
            }
            .padding(.top, 8)

            Text("For lawful investigative and educational use only.")
                .font(.footnote).foregroundStyle(.tertiary).padding(.top, 24)
        }
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .preferredColorScheme(.dark)
    }

    private func step(_ text: String) -> some View {
        HStack(spacing: 10) { ProgressView().controlSize(.small); Text(text).foregroundStyle(.secondary) }
    }

    @ViewBuilder
    private func needsTools(_ missing: [String]) -> some View {
        VStack(spacing: 12) {
            Text("Robin needs \(missing.joined(separator: " and ")) to run.")
                .font(.headline)
            Text("Tor routes searches to .onion sites; uv sets up Robin's Python environment.")
                .foregroundStyle(.secondary).multilineTextAlignment(.center).frame(maxWidth: 440)
            if backend.hasHomebrew {
                Button("Install with Homebrew") { backend.installTools() }
                    .keyboardShortcut(.defaultAction).controlSize(.large)
                Text("brew install \(missing.joined(separator: " "))").font(.caption.monospaced()).foregroundStyle(.tertiary)
            } else {
                Text("Install Homebrew from brew.sh, then run:").foregroundStyle(.secondary)
                Text("brew install \(missing.joined(separator: " "))").font(.body.monospaced()).textSelection(.enabled)
                Button("Check Again") { backend.retry() }
            }
        }
    }
}

struct LogView: View {
    @EnvironmentObject var backend: Backend
    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 1) {
                    ForEach(Array(backend.log.enumerated()), id: \.offset) { i, line in
                        Text(line).font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(line.contains("ERROR") ? .red : .secondary)
                            .textSelection(.enabled).id(i)
                    }
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(Color(nsColor: .textBackgroundColor).opacity(0.4))
            .onChange(of: backend.log.count) { _, n in proxy.scrollTo(n - 1, anchor: .bottom) }
            .onAppear { proxy.scrollTo(backend.log.count - 1, anchor: .bottom) }
        }
    }
}
