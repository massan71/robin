import Foundation
import AppKit
import Darwin

/// Owns everything that runs behind the window: first-run setup, Tor and
/// Robin's Streamlit server.
@MainActor
final class Backend: ObservableObject {
    static let shared = Backend()

    enum Phase: Equatable {
        case idle
        case needsTools([String])
        case installingTools
        case preparing(String)
        case bootstrapping(Int)
        case startingRobin
        case ready
        case failed(String)
    }

    @Published var phase: Phase = .idle
    @Published var log: [String] = []
    @Published var url: URL?
    @Published var showLog = false
    @Published var reloadToken = UUID()
    @Published private(set) var usingExternalTor = false
    /// nil: not checked yet. true: the Tor Project confirmed traffic exits via Tor.
    @Published private(set) var torVerified: Bool?

    static let torPort: UInt16 = 9050   // Robin hard-codes socks5h://127.0.0.1:9050
    private var torProcess: Process?
    private var robinProcess: Process?
    private var started = false
    private var stopping = false
    private var logHandle: FileHandle?
    private var promptedForKeys = false
    /// Set once when Robin is up with no model provider; the window opens Settings.
    @Published var wantsSettings = false

    // MARK: - Lifecycle

    func startIfNeeded() {
        guard !started else { return }
        started = true
        Task { await start() }
    }

    func retry() {
        Task { await start() }
    }

    func start() async {
        stopping = false
        url = nil
        do {
            try Paths.ensureDirectories()
            openLogFile()
            killStaleChildren()

            let missing = missingTools()
            if !missing.isEmpty {
                phase = .needsTools(missing)
                return
            }

            phase = .preparing("Copying Robin…")
            try syncSource()

            phase = .preparing("Setting up Python (first launch can take a few minutes)…")
            try await ensurePythonEnv()

            try await startTor()

            try await startRobin()
        } catch {
            append("ERROR: \(error.localizedDescription)")
            phase = .failed(error.localizedDescription)
        }
    }

    func restartRobin() {
        Task {
            stopRobin()
            do {
                if torProcess == nil && !usingExternalTor { try await startTor() }
                try await startRobin()
            } catch {
                append("ERROR: \(error.localizedDescription)")
                phase = .failed(error.localizedDescription)
            }
        }
    }

    func reinstallPython() {
        Task {
            stopRobin()
            try? FileManager.default.removeItem(at: Paths.venv)
            await start()
        }
    }

    func stopAll() {
        stopping = true
        stopRobin()
        if let tor = torProcess, tor.isRunning {
            tor.terminate()
            tor.waitUntilExit()
        }
        torProcess = nil
        try? FileManager.default.removeItem(at: Paths.pidFile)
    }

    private func stopRobin() {
        guard let p = robinProcess else { return }
        robinProcess = nil
        if p.isRunning {
            p.terminate()
            let deadline = Date().addingTimeInterval(5)
            while p.isRunning && Date() < deadline { usleep(50_000) }
            if p.isRunning { kill(p.processIdentifier, SIGKILL) }
        }
        url = nil
        writePidFile()
    }

    // MARK: - Tools

    func missingTools() -> [String] {
        ["tor", "uv"].filter { Paths.which($0) == nil }
    }

    var hasHomebrew: Bool { Paths.which("brew") != nil }

    func installTools() {
        guard case .needsTools(let missing) = phase, let brew = Paths.which("brew") else { return }
        phase = .installingTools
        Task {
            do {
                append("$ brew install \(missing.joined(separator: " "))")
                let status = try await runTool(brew, ["install"] + missing)
                if status != 0 { throw RobinError("Homebrew exited with status \(status). See the log for details.") }
                await start()
            } catch {
                append("ERROR: \(error.localizedDescription)")
                phase = .failed(error.localizedDescription)
            }
        }
    }

    // MARK: - Source and Python

    /// Robin writes caches next to its source, so run a copy in Application
    /// Support and refresh it whenever the bundled version changes.
    private func syncSource() throws {
        guard let src = Paths.bundledSource,
              FileManager.default.fileExists(atPath: src.path) else {
            throw RobinError("Robin's source is missing from the app bundle.")
        }
        let stampName = ".bundle-stamp"
        let bundled = (try? String(contentsOf: src.appendingPathComponent(stampName), encoding: .utf8)) ?? UUID().uuidString
        let installed = try? String(contentsOf: Paths.app.appendingPathComponent(stampName), encoding: .utf8)
        if bundled == installed { return }
        append("Installing Robin source (\(bundled.trimmingCharacters(in: .whitespacesAndNewlines)))")
        try? FileManager.default.removeItem(at: Paths.app)
        try FileManager.default.copyItem(at: src, to: Paths.app)
    }

    private func ensurePythonEnv() async throws {
        guard let uv = Paths.which("uv") else { throw RobinError("uv is not installed.") }
        let reqURL = Paths.app.appendingPathComponent("requirements.txt")
        let requirements = try String(contentsOf: reqURL, encoding: .utf8)
        let stampURL = Paths.venv.appendingPathComponent(".requirements-stamp")
        let python = Paths.venv.appendingPathComponent("bin/python")
        let installed = try? String(contentsOf: stampURL, encoding: .utf8)
        if installed == requirements && FileManager.default.isExecutableFile(atPath: python.path) { return }

        if !FileManager.default.isExecutableFile(atPath: python.path) {
            // Robin's Docker image runs Python 3.11; uv fetches it if needed.
            append("$ uv venv --python 3.11")
            let s = try await runTool(uv, ["venv", "--python", "3.11", "--seed", Paths.venv.path])
            if s != 0 { throw RobinError("Could not create the Python environment (uv exited \(s)).") }
        }
        append("$ uv pip install -r requirements.txt")
        let s = try await runTool(uv, ["pip", "install", "--python", python.path, "-r", reqURL.path],
                                  cwd: Paths.app)
        if s != 0 { throw RobinError("Installing Robin's Python packages failed (uv exited \(s)).") }
        try requirements.write(to: stampURL, atomically: true, encoding: .utf8)
    }

    // MARK: - Tor

    private func startTor() async throws {
        if isPortOpen(Self.torPort) {
            usingExternalTor = torProcess == nil
            guard usingExternalTor else { return }
            // Something else owns the port. Only use it if it really is Tor:
            // otherwise searches would leave this Mac un-anonymised.
            phase = .preparing("Port \(Self.torPort) is in use: checking that it is Tor…")
            append("Port \(Self.torPort) is already in use: checking that it is Tor before using it.")
            switch await verifyTor(attempts: 2) {
            case .verified(let ip):
                torVerified = true
                append("Verified: the existing listener is Tor (exit \(ip)).")
            case .notTor(let ip):
                torVerified = false
                throw RobinError("Port \(Self.torPort) is used by a proxy that is not Tor (traffic exits as \(ip)). Robin will not search through it. Stop that program and try again.")
            case .failed(let why):
                torVerified = false
                throw RobinError("Port \(Self.torPort) is used by another program, and it could not be confirmed as Tor (\(why)). Robin will not search through it. Stop that program, or check your connection, and try again.")
            }
            return
        }
        usingExternalTor = false
        guard let tor = Paths.which("tor") else { throw RobinError("tor is not installed.") }
        phase = .bootstrapping(0)
        try? "".write(to: Paths.torLog, atomically: true, encoding: .utf8)

        let p = Process()
        p.executableURL = tor
        p.arguments = [
            "-f", "/dev/null", "--ignore-missing-torrc",
            "--SocksPort", "127.0.0.1:\(Self.torPort)",
            "--DataDirectory", Paths.tor.path,
            "--Log", "notice file \(Paths.torLog.path)",
            "--Log", "warn stdout",
            // Tor quits by itself if this app dies without cleaning up.
            "__OwningControllerProcess", "\(getpid())",
        ]
        attachOutput(p, prefix: "tor")
        p.terminationHandler = { [weak self] proc in
            Task { @MainActor in
                guard let self, self.torProcess === proc else { return }
                self.torProcess = nil
                if !self.stopping {
                    self.append("Tor exited (status \(proc.terminationStatus)).")
                    if self.phase != .ready { self.phase = .failed("Tor stopped unexpectedly. Check the log.") }
                }
            }
        }
        try p.run()
        torProcess = p
        writePidFile()
        append("Started Tor (pid \(p.processIdentifier))")

        let deadline = Date().addingTimeInterval(120)
        var lastPct = -1
        while Date() < deadline {
            guard torProcess?.isRunning == true else { throw RobinError("Tor failed to start. Check the log.") }
            let pct = torBootstrapPercent()
            if pct != lastPct { lastPct = pct; phase = .bootstrapping(pct); append("Tor bootstrapped \(pct)%") }
            if pct >= 100 { break }
            try await Task.sleep(for: .milliseconds(500))
        }
        if lastPct < 100 { append("WARNING: Tor has not finished bootstrapping; starting Robin anyway.") }

        phase = .preparing("Confirming traffic goes through Tor…")
        switch await verifyTor(attempts: 3) {
        case .verified(let ip):
            torVerified = true
            append("Verified with the Tor Project: traffic exits through Tor (\(ip)).")
        case .notTor(let ip):
            // Our own tor binary should never do this; refuse rather than guess.
            torVerified = false
            throw RobinError("The Tor Project reports this traffic is not Tor (\(ip)). Robin will not start.")
        case .failed(let why):
            torVerified = false
            append("WARNING: could not confirm Tor with the Tor Project (\(why)). Tor is running; searches may still work.")
        }
    }

    enum TorCheck { case verified(String), notTor(String), failed(String) }

    /// Ask the Tor Project, through the SOCKS port, whether we arrive via Tor.
    private func verifyTor(attempts: Int) async -> TorCheck {
        var last = TorCheck.failed("no answer")
        for i in 0..<attempts {
            if i > 0 { try? await Task.sleep(for: .seconds(3)) }
            let (status, out) = await capture(URL(fileURLWithPath: "/usr/bin/curl"), [
                "--socks5-hostname", "127.0.0.1:\(Self.torPort)", "--silent", "--max-time", "40",
                "https://check.torproject.org/api/ip",
            ])
            guard status == 0,
                  let obj = try? JSONSerialization.jsonObject(with: Data(out.utf8)) as? [String: Any],
                  let isTor = obj["IsTor"] as? Bool else {
                last = .failed(status == 0 ? "unexpected answer" : "no connection through port \(Self.torPort)")
                continue
            }
            let ip = obj["IP"] as? String ?? "?"
            return isTor ? .verified(ip) : .notTor(ip)
        }
        return last
    }

    private func capture(_ exe: URL, _ args: [String]) async -> (Int32, String) {
        await withCheckedContinuation { cont in
            let p = Process()
            p.executableURL = exe
            p.arguments = args
            let pipe = Pipe()
            p.standardOutput = pipe
            p.standardError = FileHandle.nullDevice
            p.terminationHandler = { proc in
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                cont.resume(returning: (proc.terminationStatus, String(decoding: data, as: UTF8.self)))
            }
            do { try p.run() } catch { cont.resume(returning: (-1, "")) }
        }
    }

    private func torBootstrapPercent() -> Int {
        guard let text = try? String(contentsOf: Paths.torLog, encoding: .utf8) else { return 0 }
        var pct = 0
        for line in text.split(separator: "\n") {
            guard let r = line.range(of: "Bootstrapped ") else { continue }
            let digits = line[r.upperBound...].prefix { $0.isNumber }
            if let v = Int(digits) { pct = max(pct, v) }
        }
        return pct
    }

    // MARK: - Robin

    private func startRobin() async throws {
        phase = .startingRobin
        let python = Paths.venv.appendingPathComponent("bin/python")
        let env = robinEnvironment()
        guard let launcher = Paths.launcher else { throw RobinError("robin_launcher.py is missing from the app bundle.") }
        let port = randomFreePort()

        // Warm the model list, like the Docker entrypoint does. Never fatal.
        append("Refreshing model list…")
        _ = try? await runTool(python, ["-c", "import model_registry; model_registry.refresh(verbose=True)"],
                               env: env, cwd: Paths.app, timeout: 30)

        let p = Process()
        p.executableURL = python
        p.currentDirectoryURL = Paths.app
        p.environment = env
        // The launcher binds 127.0.0.1:<port> and refuses any request that does
        // not name exactly that address (see robin_launcher.py).
        p.arguments = [
            launcher.path, "\(port)", "run", "ui.py",
            "--server.headless", "true",
            "--server.runOnSave", "false",
            "--server.fileWatcherType", "none",
            "--browser.gatherUsageStats", "false",
            "--client.toolbarMode", "minimal",   // no "Deploy" button
        ]
        attachOutput(p, prefix: "robin")
        p.terminationHandler = { [weak self] proc in
            Task { @MainActor in
                guard let self, self.robinProcess === proc else { return }
                self.robinProcess = nil
                self.url = nil
                if !self.stopping {
                    self.append("Robin exited (status \(proc.terminationStatus)).")
                    self.phase = .failed("Robin stopped unexpectedly. Check the log, then restart it.")
                }
            }
        }
        try p.run()
        robinProcess = p
        writePidFile()
        append("Started Robin on 127.0.0.1:\(port) behind the Host/Origin guard (pid \(p.processIdentifier))")

        let base = URL(string: "http://127.0.0.1:\(port)/")!
        let health = base.appendingPathComponent("_stcore/health")
        let deadline = Date().addingTimeInterval(90)
        while Date() < deadline {
            guard robinProcess === p, p.isRunning else { throw RobinError("Robin failed to start. Check the log.") }
            if let (_, resp) = try? await URLSession.shared.data(from: health),
               (resp as? HTTPURLResponse)?.statusCode == 200 {
                url = base
                phase = .ready
                append("Robin is ready at \(base.absoluteString)")
                if !AppSettings.hasAnyProvider && !promptedForKeys {
                    promptedForKeys = true
                    wantsSettings = true
                }
                return
            }
            try await Task.sleep(for: .milliseconds(500))
        }
        throw RobinError("Robin did not answer within 90 seconds.")
    }

    private func robinEnvironment() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = Paths.searchPath.joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"
        env["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
        env["ROBIN_MAC_APP"] = "1"   // the page then points to Settings for API keys
        env["ROBIN_INVESTIGATIONS_DIR"] = Paths.investigations.path
        env["ROBIN_CACHE_DIR"] = Paths.cache.path
        if usingExternalTor { env.removeValue(forKey: "ROBIN_TOR_LOG") }
        else { env["ROBIN_TOR_LOG"] = Paths.torLog.path }
        // Docker's default points at host.docker.internal; natively Ollama is local.
        env["OLLAMA_BASE_URL"] = AppSettings.ollamaBaseURL
        for key in AppSettings.secretNames {
            if let v = Keychain.get(key), !v.isEmpty { env[key] = v } else { env.removeValue(forKey: key) }
        }
        for (k, v) in AppSettings.extraEnvironment { env[k] = v }
        return env
    }

    // MARK: - Processes

    @discardableResult
    private func runTool(_ exe: URL, _ args: [String], env: [String: String]? = nil,
                         cwd: URL? = nil, timeout: TimeInterval? = nil) async throws -> Int32 {
        let p = Process()
        p.executableURL = exe
        p.arguments = args
        var e = env ?? ProcessInfo.processInfo.environment
        e["PATH"] = Paths.searchPath.joined(separator: ":")
        e["HOMEBREW_NO_ENV_HINTS"] = "1"
        p.environment = e
        if let cwd { p.currentDirectoryURL = cwd }
        attachOutput(p, prefix: exe.lastPathComponent)
        return try await withCheckedThrowingContinuation { cont in
            p.terminationHandler = { cont.resume(returning: $0.terminationStatus) }
            do { try p.run() } catch { cont.resume(throwing: error); return }
            if let timeout {
                DispatchQueue.global().asyncAfter(deadline: .now() + timeout) {
                    if p.isRunning { p.terminate() }
                }
            }
        }
    }

    private nonisolated func attachOutput(_ p: Process, prefix: String) {
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        // Output arrives in arbitrary chunks: only log whole lines.
        let buffer = LineBuffer()
        pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            let lines = data.isEmpty ? buffer.flush() : buffer.feed(data)
            if data.isEmpty { h.readabilityHandler = nil }
            guard !lines.isEmpty else { return }
            Task { @MainActor in
                for line in lines { self?.append("[\(prefix)] \(line)") }
            }
        }
    }

    // MARK: - Leftovers from a crash

    private func writePidFile() {
        let pids = [torProcess, robinProcess].compactMap { $0 }.filter(\.isRunning).map { "\($0.processIdentifier)" }
        try? pids.joined(separator: "\n").write(to: Paths.pidFile, atomically: true, encoding: .utf8)
    }

    private func killStaleChildren() {
        guard torProcess == nil, robinProcess == nil,
              let text = try? String(contentsOf: Paths.pidFile, encoding: .utf8) else { return }
        for pid in text.split(separator: "\n").compactMap({ pid_t($0) }) where kill(pid, 0) == 0 {
            var buf = [CChar](repeating: 0, count: Int(MAXPATHLEN))
            guard proc_pidpath(pid, &buf, UInt32(buf.count)) > 0 else { continue }
            let path = String(cString: buf)
            let name = (path as NSString).lastPathComponent
            if name == "tor" || name.hasPrefix("python") {
                append("Stopping leftover \(name) (pid \(pid)) from a previous run")
                kill(pid, SIGTERM)
            }
        }
        try? FileManager.default.removeItem(at: Paths.pidFile)
        usleep(500_000)
    }

    // MARK: - Log

    private func openLogFile() {
        guard logHandle == nil else { return }
        FileManager.default.createFile(atPath: Paths.appLog.path, contents: nil)
        logHandle = try? FileHandle(forWritingTo: Paths.appLog)
    }

    func append(_ line: String) {
        log.append(line)
        if log.count > 3000 { log.removeFirst(log.count - 3000) }
        logHandle?.write(Data((line + "\n").utf8))
    }
}

final class LineBuffer: @unchecked Sendable {
    private var pending = Data()
    private let lock = NSLock()

    func feed(_ data: Data) -> [String] {
        lock.lock(); defer { lock.unlock() }
        pending.append(data)
        var out: [String] = []
        while let i = pending.firstIndex(where: { $0 == 0x0A || $0 == 0x0D }) {
            let line = String(decoding: pending[pending.startIndex..<i], as: UTF8.self)
            pending.removeSubrange(pending.startIndex...i)
            if !line.trimmingCharacters(in: .whitespaces).isEmpty { out.append(line) }
        }
        return out
    }

    func flush() -> [String] {
        lock.lock(); defer { lock.unlock() }
        let line = String(decoding: pending, as: UTF8.self)
        pending.removeAll()
        return line.trimmingCharacters(in: .whitespaces).isEmpty ? [] : [line]
    }
}

struct RobinError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

// MARK: - Ports

func isPortOpen(_ port: UInt16) -> Bool {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { return false }
    defer { close(fd) }
    var addr = sockaddr_in()
    addr.sin_family = sa_family_t(AF_INET)
    addr.sin_port = port.bigEndian
    addr.sin_addr.s_addr = inet_addr("127.0.0.1")
    let r = withUnsafePointer(to: &addr) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
        }
    }
    return r == 0
}

/// A port the kernel picks, so Robin's address is not a well-known one.
func randomFreePort() -> UInt16 {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { return 8501 }
    defer { close(fd) }
    var addr = sockaddr_in()
    addr.sin_family = sa_family_t(AF_INET)
    addr.sin_port = 0
    addr.sin_addr.s_addr = inet_addr("127.0.0.1")
    var len = socklen_t(MemoryLayout<sockaddr_in>.size)
    let ok = withUnsafeMutablePointer(to: &addr) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            bind(fd, $0, len) == 0 && getsockname(fd, $0, &len) == 0
        }
    }
    return ok ? UInt16(bigEndian: addr.sin_port) : 8501
}
