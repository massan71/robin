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
        .background(Theme.background)
        .toolbarBackground(Theme.background, for: .windowToolbar)
        .toolbarBackground(.visible, for: .windowToolbar)
        .preferredColorScheme(.dark)
        .tint(Theme.accent)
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
        HStack(spacing: 7) {
            Circle().fill(color).frame(width: 7, height: 7)
                .shadow(color: color.opacity(0.9), radius: 3)
            Text(text).font(.callout.weight(.medium)).foregroundStyle(.secondary)
        }
        .padding(.horizontal, 4)
        .help(help)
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
            let tor = backend.usingExternalTor ? "System Tor" : "Tor"
            return backend.torVerified == true ? "\(tor) verified" : "\(tor) not verified"
        case .bootstrapping(let p): return "Connecting to Tor · \(p)%"
        case .failed: return "Stopped"
        case .needsTools: return "Setup needed"
        default: return "Starting…"
        }
    }
    private var help: String {
        switch backend.phase {
        case .ready where backend.torVerified == true:
            return "Searches and page reads go through Tor, checked with the Tor Project."
        case .ready:
            return "Robin is running, but the Tor check did not confirm the route."
        default:
            return "Robin's status"
        }
    }
}

struct StatusView: View {
    @EnvironmentObject var backend: Backend

    var body: some View {
        VStack(spacing: 0) {
            Spacer(minLength: 24)
            if let logo = NSImage(named: "AppIcon") ?? NSApp.applicationIconImage {
                Image(nsImage: logo).resizable().frame(width: 104, height: 104)
                    .shadow(color: Theme.accent.opacity(0.55), radius: 26, y: 8)
            }
            Text("Robin").font(.system(size: 34, weight: .bold)).padding(.top, 14)
            Text("AI-powered dark web OSINT").font(.title3).foregroundStyle(.secondary).padding(.top, 2)

            Group {
                switch backend.phase {
                case .idle:
                    card { ProgressView().controlSize(.small) }
                case .needsTools(let missing):
                    card { needsTools(missing) }
                case .installingTools:
                    card { step("Installing tools with Homebrew…") }
                case .preparing(let msg):
                    card { step(msg) }
                case .bootstrapping(let pct):
                    card {
                        VStack(spacing: 10) {
                            ProgressView(value: Double(pct), total: 100).frame(width: 300)
                            Text("Connecting to Tor… \(pct)%").foregroundStyle(.secondary)
                        }
                    }
                case .startingRobin:
                    card { step("Starting Robin…") }
                case .ready:
                    EmptyView()
                case .failed(let msg):
                    card {
                        VStack(spacing: 14) {
                            Label(msg, systemImage: "exclamationmark.triangle.fill")
                                .foregroundStyle(.red).multilineTextAlignment(.center).frame(maxWidth: 460)
                            HStack {
                                Button("Show Log") { backend.showLog = true }
                                Button("Try Again") { backend.retry() }.keyboardShortcut(.defaultAction)
                            }
                        }
                    }
                }
            }
            .padding(.top, 28)

            Spacer(minLength: 24)
            Text("For lawful investigative and educational use only.")
                .font(.footnote).foregroundStyle(.tertiary).padding(.bottom, 22)
        }
        .padding(.horizontal, 40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(
            RadialGradient(colors: [Theme.accent.opacity(0.22), .clear],
                           center: .top, startRadius: 0, endRadius: 560)
        )
    }

    private func card<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        content()
            .padding(.horizontal, 26).padding(.vertical, 18)
            .background(RoundedRectangle(cornerRadius: 14).fill(Theme.surface))
            .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.border))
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
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(Theme.surface)
            .onChange(of: backend.log.count) { _, n in proxy.scrollTo(n - 1, anchor: .bottom) }
            .onAppear { proxy.scrollTo(backend.log.count - 1, anchor: .bottom) }
        }
    }
}
