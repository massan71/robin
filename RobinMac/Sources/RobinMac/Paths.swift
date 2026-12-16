import Foundation

enum Paths {
    static let support: URL = {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return base.appendingPathComponent("Robin", isDirectory: true)
    }()
    /// Writable copy of Robin's Python source (the bundle stays untouched and signed).
    static let app = support.appendingPathComponent("app", isDirectory: true)
    static let venv = support.appendingPathComponent("venv", isDirectory: true)
    static let tor = support.appendingPathComponent("tor", isDirectory: true)
    static let logs = support.appendingPathComponent("logs", isDirectory: true)
    static let cache = support.appendingPathComponent("cache", isDirectory: true)
    static let investigations = support.appendingPathComponent("investigations", isDirectory: true)
    static let torLog = logs.appendingPathComponent("tor-notices.log")
    static let appLog = logs.appendingPathComponent("robin.log")
    static let pidFile = support.appendingPathComponent("children.pid")
    /// Starts Streamlit with the Host/Origin guard (Resources/robin_launcher.py).
    static var launcher: URL? { Bundle.main.url(forResource: "robin_launcher", withExtension: "py") }

    /// Robin's source as shipped inside the .app.
    static var bundledSource: URL? {
        Bundle.main.resourceURL?.appendingPathComponent("robin", isDirectory: true)
    }

    /// GUI apps start with a bare PATH, so look where Homebrew puts things too.
    static let searchPath: [String] = {
        var dirs = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        if let p = ProcessInfo.processInfo.environment["PATH"] {
            for d in p.split(separator: ":").map(String.init) where !dirs.contains(d) { dirs.append(d) }
        }
        return dirs
    }()

    static func which(_ tool: String) -> URL? {
        for dir in searchPath {
            let url = URL(fileURLWithPath: dir).appendingPathComponent(tool)
            if FileManager.default.isExecutableFile(atPath: url.path) { return url }
        }
        return nil
    }

    static func ensureDirectories() throws {
        let fm = FileManager.default
        for dir in [support, logs, cache, investigations] {
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        // Logs and saved investigations: owner only.
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: support.path)
        // Tor refuses a DataDirectory that others can read.
        try fm.createDirectory(at: tor, withIntermediateDirectories: true,
                               attributes: [.posixPermissions: 0o700])
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tor.path)
    }
}
