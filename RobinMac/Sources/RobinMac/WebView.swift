import SwiftUI
import WebKit

/// Robin's UI. This web view does not go through Tor, so it must never load
/// anything except Robin itself: an image or font from elsewhere, planted in a
/// summary by a scraped page, would reach that server from this Mac's real IP.
struct WebView: NSViewRepresentable {
    let url: URL
    let reloadToken: UUID

    func makeCoordinator() -> Coordinator { Coordinator(origin: url) }

    func makeNSView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        // Nothing persists between launches: no cookies or cache on disk.
        config.websiteDataStore = .nonPersistent()
        let view = WKWebView(frame: .zero, configuration: config)
        view.navigationDelegate = context.coordinator
        view.uiDelegate = context.coordinator
        view.allowsBackForwardNavigationGestures = false
        view.setValue(false, forKey: "drawsBackground")   // no white flash before Streamlit paints
        view.underPageBackgroundColor = Theme.nsBackground  // overscroll shows the page colour
        context.coordinator.lastToken = reloadToken
        context.coordinator.installRulesThenLoad(view)
        return view
    }

    func updateNSView(_ view: WKWebView, context: Context) {
        let c = context.coordinator
        if c.origin != url {
            c.origin = url
            c.installRulesThenLoad(view)
        } else if c.lastToken != reloadToken {
            view.reload()
        }
        c.lastToken = reloadToken
    }

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
        var origin: URL
        var lastToken: UUID?
        init(origin: URL) { self.origin = origin }

        // MARK: Content blocking

        /// Block every load, then allow only Robin's own address and inline data.
        private func ruleList() -> String {
            let hostPort = "127\\\\.0\\\\.0\\\\.1:\(origin.port ?? 80)"
            let allow = ["^http://\(hostPort)/", "^ws://\(hostPort)/", "^data:", "^blob:", "^about:"]
            var rules = [#"{"trigger":{"url-filter":".*"},"action":{"type":"block"}}"#]
            rules += allow.map { #"{"trigger":{"url-filter":"\#($0)"},"action":{"type":"ignore-previous-rules"}}"# }
            return "[" + rules.joined(separator: ",") + "]"
        }

        func installRulesThenLoad(_ view: WKWebView) {
            let id = "robin-only-\(origin.port ?? 0)"
            WKContentRuleListStore.default().compileContentRuleList(
                forIdentifier: id, encodedContentRuleList: ruleList()
            ) { [weak self, weak view] list, error in
                guard let self, let view else { return }
                guard let list else {
                    // Fail closed: without the rules, show nothing.
                    Backend.shared.append("ERROR: could not install the web view's network rules: \(error?.localizedDescription ?? "unknown")")
                    view.loadHTMLString("<body style='background:#000;color:#f55;font:14px -apple-system;padding:40px'>Robin's window could not be secured, so it was not loaded. See the log.</body>", baseURL: nil)
                    return
                }
                view.configuration.userContentController.removeAllContentRuleLists()
                view.configuration.userContentController.add(list)
                view.load(URLRequest(url: self.origin))
            }
        }

        private func isLocal(_ url: URL?) -> Bool {
            guard let url else { return true }
            if ["blob", "data", "about"].contains(url.scheme ?? "") { return true }
            return url.host == origin.host && url.port == origin.port
        }

        // MARK: Navigation

        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            if action.shouldPerformDownload { decisionHandler(.download); return }
            guard let target = action.request.url, !isLocal(target) else { decisionHandler(.allow); return }
            decisionHandler(.cancel)
            if action.navigationType == .linkActivated {
                LinkGuard.confirm(target, in: webView.window)
            } else {
                Backend.shared.append("Blocked a navigation away from Robin to \(target.host ?? target.absoluteString)")
            }
        }

        func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            decisionHandler(response.canShowMIMEType ? .allow : .download)
        }

        func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
            download.delegate = self
        }

        func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
            download.delegate = self
        }

        // target=_blank
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            if let u = action.request.url {
                if isLocal(u) { webView.load(action.request) } else { LinkGuard.confirm(u, in: webView.window) }
            }
            return nil
        }

        // MARK: Downloads (Streamlit's download buttons save to ~/Downloads)

        func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                      suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
            let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
            let safeName = (suggestedFilename as NSString).lastPathComponent
            var dest = dir.appendingPathComponent(safeName.isEmpty ? "robin-download" : safeName)
            let stem = dest.deletingPathExtension().lastPathComponent
            let ext = dest.pathExtension
            var n = 1
            while FileManager.default.fileExists(atPath: dest.path) {
                n += 1
                dest = dir.appendingPathComponent(ext.isEmpty ? "\(stem) \(n)" : "\(stem) \(n).\(ext)")
            }
            completionHandler(dest)
        }

        func downloadDidFinish(_ download: WKDownload) {
            NSSound(named: "Glass")?.play()
        }

        // File pickers (st.file_uploader).
        func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
            let panel = NSOpenPanel()
            panel.allowsMultipleSelection = parameters.allowsMultipleSelection
            panel.canChooseDirectories = parameters.allowsDirectories
            panel.begin { completionHandler($0 == .OK ? panel.urls : nil) }
        }
    }
}

/// Every link that leaves Robin goes through here: nothing opens outside Tor
/// without the user choosing it.
enum LinkGuard {
    static let torBrowserID = "org.torproject.torbrowser"

    static var torBrowser: URL? {
        NSWorkspace.shared.urlForApplication(withBundleIdentifier: torBrowserID)
    }

    @MainActor
    static func confirm(_ url: URL, in window: NSWindow?) {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else {
            Backend.shared.append("Ignored a link with scheme \(url.scheme ?? "none")")
            return
        }
        let isOnion = (url.host ?? "").lowercased().hasSuffix(".onion")
        let alert = NSAlert()
        alert.messageText = isOnion ? "Open this .onion link?" : "This link leaves Tor"
        alert.informativeText = isOnion
            ? "\(url.absoluteString)\n\nA normal browser cannot open .onion sites. Open it in Tor Browser, or copy it."
            : "\(url.absoluteString)\n\nA normal browser opens this directly, so the site sees your real IP address. Open it in Tor Browser instead, or copy it."
        alert.alertStyle = isOnion ? .informational : .warning

        var actions: [() -> Void] = []
        if let tb = torBrowser {
            alert.addButton(withTitle: "Open in Tor Browser")
            actions.append { NSWorkspace.shared.open([url], withApplicationAt: tb, configuration: .init()) }
        }
        alert.addButton(withTitle: "Copy Link")
        actions.append {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(url.absoluteString, forType: .string)
        }
        if !isOnion {
            alert.addButton(withTitle: "Open Without Tor")
            actions.append { NSWorkspace.shared.open(url) }
            alert.buttons.last?.hasDestructiveAction = true
        }
        alert.addButton(withTitle: "Cancel")
        actions.append {}
        alert.buttons.last?.keyEquivalent = "\u{1b}"
        if torBrowser == nil {
            alert.informativeText += "\n\nTor Browser is not installed (torproject.org)."
        }

        let run: (NSApplication.ModalResponse) -> Void = { r in
            let i = r.rawValue - NSApplication.ModalResponse.alertFirstButtonReturn.rawValue
            if actions.indices.contains(i) { actions[i]() }
        }
        if let window { alert.beginSheetModal(for: window, completionHandler: run) }
        else { run(alert.runModal()) }
    }
}
