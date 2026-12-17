import Darwin
import Foundation
import Security

public enum LocalRuntimeState: Equatable, Sendable {
    case stopped
    case starting(String)
    case running(pgPort: Int, serverPort: Int)
    case unavailable(String)
    case failed(String)
}

public struct LocalRuntimePaths: Equatable, Sendable {
    public let runtimeRoot: URL
    public let xbrainHome: URL

    public init(
        runtimeRoot: URL = LocalRuntimePaths.defaultRuntimeRoot(),
        xbrainHome: URL = LocalRuntimePaths.defaultXBrainHome()
    ) {
        self.runtimeRoot = runtimeRoot
        self.xbrainHome = xbrainHome
    }

    public static func defaultRuntimeRoot() -> URL {
        if let res = Bundle.main.resourceURL {
            return res.appendingPathComponent("runtime", isDirectory: true)
        }
        return URL(fileURLWithPath: "/Applications/xBrain.app/Contents/Resources/runtime", isDirectory: true)
    }

    public static func defaultXBrainHome() -> URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".xbrain", isDirectory: true)
    }

    public var pgBinDir: URL { runtimeRoot.appendingPathComponent("postgres/bin", isDirectory: true) }
    public var pgLibDir: URL { runtimeRoot.appendingPathComponent("postgres/lib/postgresql", isDirectory: true) }
    public var pgShareDir: URL { runtimeRoot.appendingPathComponent("postgres/share/postgresql", isDirectory: true) }
    public var initdb: URL { pgBinDir.appendingPathComponent("initdb") }
    public var pgCtl: URL { pgBinDir.appendingPathComponent("pg_ctl") }
    public var postgres: URL { pgBinDir.appendingPathComponent("postgres") }
    public var pgIsReady: URL { pgBinDir.appendingPathComponent("pg_isready") }
    public var psql: URL { pgBinDir.appendingPathComponent("psql") }
    public var pgDump: URL { pgBinDir.appendingPathComponent("pg_dump") }
    public var pythonBin: URL { runtimeRoot.appendingPathComponent("python/bin/python3") }

    public var pgDataDir: URL { xbrainHome.appendingPathComponent("pgdata", isDirectory: true) }
    public var dataDir: URL { xbrainHome.appendingPathComponent("data", isDirectory: true) }
    public var logsDir: URL { xbrainHome.appendingPathComponent("logs", isDirectory: true) }
    public var runDir: URL { xbrainHome.appendingPathComponent("run", isDirectory: true) }
    public var envFile: URL { xbrainHome.appendingPathComponent(".env") }
    public var pgLogFile: URL { logsDir.appendingPathComponent("postgres.log") }
    public var serverLogFile: URL { logsDir.appendingPathComponent("server.log") }

    public var isBundledRuntimeAvailable: Bool {
        let fm = FileManager.default
        return fm.isExecutableFile(atPath: initdb.path)
            && fm.isExecutableFile(atPath: pgCtl.path)
            && fm.isExecutableFile(atPath: postgres.path)
            && fm.isExecutableFile(atPath: pythonBin.path)
    }
}

public final class LocalRuntimeManager: @unchecked Sendable {
    public static let strippedHostEnvKeys: Set<String> = [
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "PGHOST",
        "PGPORT",
        "PGDATA",
        "PGUSER",
        "PGPASSWORD",
        "PGDATABASE",
        "DYLD_LIBRARY_PATH",
        "DYLD_FALLBACK_LIBRARY_PATH",
    ]

    public let paths: LocalRuntimePaths
    public private(set) var activePGPort: Int = 15432
    public private(set) var activeServerPort: Int = 8765
    public private(set) var state: LocalRuntimeState = .stopped
    public var onStateChanged: (@Sendable (LocalRuntimeState) -> Void)?

    private var serverProcess: Process?
    private let lock = NSLock()

    public init(paths: LocalRuntimePaths = LocalRuntimePaths()) {
        self.paths = paths
    }

    public static func sanitizedEnvironment(
        base: [String: String] = ProcessInfo.processInfo.environment,
        extra: [String: String] = [:]
    ) -> [String: String] {
        var env: [String: String] = [:]
        for (k, v) in base where !strippedHostEnvKeys.contains(k) {
            env[k] = v
        }
        for (k, v) in extra {
            env[k] = v
        }
        return env
    }

    public static func findAvailablePort(startingAt startPort: Int, maxAttempts: Int = 20) -> Int {
        for offset in 0..<max(1, maxAttempts) {
            let candidate = startPort + offset
            if isPortAvailable(candidate) {
                return candidate
            }
        }
        return startPort
    }

    private static func isPortAvailable(_ port: Int) -> Bool {
        let fd = Darwin.socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { Darwin.close(fd) }

        var opt: Int32 = 1
        Darwin.setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &opt, socklen_t(MemoryLayout<Int32>.size))

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)
        addr.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))

        let bindResult = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        return bindResult == 0
    }

    private static func generateRandomHex(bytes count: Int = 16) -> String {
        var raw = [UInt8](repeating: 0, count: count)
        let status = SecRandomCopyBytes(kSecRandomDefault, count, &raw)
        if status != errSecSuccess {
            return UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        }
        return raw.map { String(format: "%02x", $0) }.joined()
    }

    @discardableResult
    public static func ensureHomeLayout(at home: URL, pgPort: Int) throws -> (password: String, databaseURL: String) {
        let fm = FileManager.default
        for sub in ["pgdata", "data", "logs", "run"] {
            try fm.createDirectory(at: home.appendingPathComponent(sub, isDirectory: true), withIntermediateDirectories: true)
        }

        let envURL = home.appendingPathComponent(".env")
        var lines: [String] = []
        var existingPassword: String?
        if fm.fileExists(atPath: envURL.path),
           let raw = try? String(contentsOf: envURL, encoding: .utf8) {
            lines = raw.components(separatedBy: .newlines)
            for line in lines {
                let trimmed = line.trimmingCharacters(in: .whitespaces)
                if trimmed.hasPrefix("POSTGRES_PASSWORD=") {
                    let val = String(trimmed.dropFirst("POSTGRES_PASSWORD=".count)).trimmingCharacters(in: .whitespacesAndNewlines)
                    if !val.isEmpty {
                        existingPassword = val
                    }
                }
            }
        }

        let password = existingPassword ?? generateRandomHex(bytes: 16)
        let databaseURL = "postgresql://xbrain:\(password)@127.0.0.1:\(pgPort)/xbrain"
        let updates: [String: String] = [
            "XBRAIN_HOME": home.path,
            "POSTGRES_PASSWORD": password,
            "DATABASE_URL": databaseURL,
            "LOCAL_DATA_DIR": home.appendingPathComponent("data", isDirectory: true).path,
        ]

        var remaining = updates
        var outLines: [String] = []
        for line in lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.isEmpty && line == lines.last { continue }
            if trimmed.isEmpty || trimmed.hasPrefix("#") || !trimmed.contains("=") {
                outLines.append(line)
                continue
            }
            let key = String(trimmed.split(separator: "=", maxSplits: 1).first ?? "").trimmingCharacters(in: .whitespaces)
            if let newVal = remaining.removeValue(forKey: key) {
                outLines.append("\(key)=\(newVal)")
            } else {
                outLines.append(line)
            }
        }
        for (k, v) in remaining.sorted(by: { $0.key < $1.key }) {
            outLines.append("\(k)=\(v)")
        }

        let body = outLines.joined(separator: "\n") + "\n"
        try body.write(to: envURL, atomically: true, encoding: .utf8)
        try? fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: envURL.path)
        return (password, databaseURL)
    }

    private func setState(_ newState: LocalRuntimeState) {
        lock.lock()
        state = newState
        lock.unlock()
        onStateChanged?(newState)
    }

    private func setActiveProcess(_ proc: Process, pgPort: Int, serverPort: Int) {
        lock.lock()
        self.serverProcess = proc
        self.activePGPort = pgPort
        self.activeServerPort = serverPort
        lock.unlock()
    }

    public func start() async -> LocalRuntimeState {
        if case .running = state {
            return state
        }
        guard paths.isBundledRuntimeAvailable else {
            let st = LocalRuntimeState.unavailable("Bundled local runtime not present in app bundle")
            setState(st)
            return st
        }

        do {
            setState(.starting("Initializing ~/.xbrain…"))
            let pgPort = Self.findAvailablePort(startingAt: 15432)
            let serverPort = Self.findAvailablePort(startingAt: 8765)
            let layout = try Self.ensureHomeLayout(at: paths.xbrainHome, pgPort: pgPort)

            let pgVersionFile = paths.pgDataDir.appendingPathComponent("PG_VERSION")
            if !FileManager.default.fileExists(atPath: pgVersionFile.path) {
                setState(.starting("Initializing PostgreSQL…"))
                if let entries = try? FileManager.default.contentsOfDirectory(at: paths.pgDataDir, includingPropertiesForKeys: nil) {
                    for entry in entries {
                        try? FileManager.default.removeItem(at: entry)
                    }
                }
                let pwFile = paths.runDir.appendingPathComponent(".pgpass_init")
                try (layout.password + "\n").write(to: pwFile, atomically: true, encoding: .utf8)
                try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: pwFile.path)
                defer { try? FileManager.default.removeItem(at: pwFile) }

                try runCommandSync(
                    executable: paths.initdb,
                    arguments: [
                        "-L", paths.pgShareDir.path,
                        "-D", paths.pgDataDir.path,
                        "-U", "xbrain",
                        "--encoding=UTF8",
                        "--auth=scram-sha-256",
                        "--pwfile=\(pwFile.path)",
                    ]
                )
            }

            setState(.starting("Starting PostgreSQL…"))
            try runCommandSync(
                executable: paths.pgCtl,
                arguments: [
                    "-D", paths.pgDataDir.path,
                    "-l", paths.pgLogFile.path,
                    "-o", "-h 127.0.0.1 -p \(pgPort) -k '\(paths.runDir.path)' -c dynamic_library_path='\(paths.pgLibDir.path):$libdir' -c extension_control_path='\(paths.pgShareDir.path):$system'",
                    "-w", "start",
                ]
            )

            try ensureDatabaseExists(pgPort: pgPort, password: layout.password)

            setState(.starting("Starting xBrain Server…"))
            let proc = try spawnServerProcess(pgPort: pgPort, serverPort: serverPort, databaseURL: layout.databaseURL)
            setActiveProcess(proc, pgPort: pgPort, serverPort: serverPort)

            let healthy = await waitForServerHealth(port: serverPort, timeoutSeconds: 30)
            guard healthy else {
                stop()
                let failState = LocalRuntimeState.failed("xBrain Server did not become healthy within 30s (see ~/.xbrain/logs/server.log)")
                setState(failState)
                return failState
            }

            let runningState = LocalRuntimeState.running(pgPort: pgPort, serverPort: serverPort)
            setState(runningState)
            return runningState
        } catch {
            stop()
            let failState = LocalRuntimeState.failed(error.localizedDescription)
            setState(failState)
            return failState
        }
    }

    public func stop() {
        lock.lock()
        let proc = serverProcess
        serverProcess = nil
        lock.unlock()

        if let proc, proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(3.0)
            while proc.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
            }
        }

        let pidFile = paths.pgDataDir.appendingPathComponent("postmaster.pid")
        if FileManager.default.isExecutableFile(atPath: paths.pgCtl.path),
           FileManager.default.fileExists(atPath: pidFile.path) {
            try? runCommandSync(
                executable: paths.pgCtl,
                arguments: ["-D", paths.pgDataDir.path, "-m", "fast", "stop"]
            )
        }
        setState(.stopped)
    }

    private func ensureDatabaseExists(pgPort: Int, password: String) throws {
        let env = Self.sanitizedEnvironment(extra: ["PGPASSWORD": password])
        let check = try runCommandOutput(
            executable: paths.psql,
            arguments: ["-h", "127.0.0.1", "-p", "\(pgPort)", "-U", "xbrain", "-d", "postgres", "-tAc", "SELECT 1 FROM pg_database WHERE datname='xbrain'"],
            environment: env
        )
        if check.trimmingCharacters(in: .whitespacesAndNewlines) != "1" {
            try runCommandSync(
                executable: paths.psql,
                arguments: ["-h", "127.0.0.1", "-p", "\(pgPort)", "-U", "xbrain", "-d", "postgres", "-c", "CREATE DATABASE xbrain"],
                environment: env
            )
        }
        try runCommandSync(
            executable: paths.psql,
            arguments: ["-h", "127.0.0.1", "-p", "\(pgPort)", "-U", "xbrain", "-d", "xbrain", "-c", "CREATE EXTENSION IF NOT EXISTS vector;"],
            environment: env
        )
    }

    private func spawnServerProcess(pgPort: Int, serverPort: Int, databaseURL: String) throws -> Process {
        let fm = FileManager.default
        if !fm.fileExists(atPath: paths.serverLogFile.path) {
            fm.createFile(atPath: paths.serverLogFile.path, contents: nil)
        }
        let logHandle = try FileHandle(forWritingTo: paths.serverLogFile)
        try logHandle.seekToEnd()

        let proc = Process()
        proc.executableURL = paths.pythonBin
        proc.arguments = ["-m", "xbrain.server"]
        proc.currentDirectoryURL = paths.xbrainHome
        proc.standardOutput = logHandle
        proc.standardError = logHandle
        proc.environment = Self.sanitizedEnvironment(extra: [
            "XBRAIN_HOME": paths.xbrainHome.path,
            "DATABASE_URL": databaseURL,
            "SERVER_HOST": "127.0.0.1",
            "SERVER_PORT": "\(serverPort)",
            "LOCAL_DATA_DIR": paths.dataDir.path,
            "PYTHONUNBUFFERED": "1",
        ])
        try proc.run()
        return proc
    }

    private func waitForServerHealth(port: Int, timeoutSeconds: TimeInterval) async -> Bool {
        guard let url = URL(string: "http://127.0.0.1:\(port)/health") else { return false }
        let deadline = Date().addingTimeInterval(timeoutSeconds)
        while Date() < deadline {
            var req = URLRequest(url: url)
            req.timeoutInterval = 1.5
            if let (_, resp) = try? await URLSession.shared.data(for: req),
               let http = resp as? HTTPURLResponse,
               http.statusCode == 200 {
                return true
            }
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
        return false
    }

    private func runCommandSync(
        executable: URL,
        arguments: [String],
        environment: [String: String]? = nil
    ) throws {
        let proc = Process()
        proc.executableURL = executable
        proc.arguments = arguments
        proc.environment = environment ?? Self.sanitizedEnvironment()
        let errPipe = Pipe()
        proc.standardError = errPipe
        try proc.run()
        proc.waitUntilExit()
        if proc.terminationStatus != 0 {
            let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            let msg = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            throw NSError(
                domain: "xBrain.LocalRuntime",
                code: Int(proc.terminationStatus),
                userInfo: [NSLocalizedDescriptionKey: msg.isEmpty ? "\(executable.lastPathComponent) exited with code \(proc.terminationStatus)" : msg]
            )
        }
    }

    private func runCommandOutput(
        executable: URL,
        arguments: [String],
        environment: [String: String]? = nil
    ) throws -> String {
        let proc = Process()
        proc.executableURL = executable
        proc.arguments = arguments
        proc.environment = environment ?? Self.sanitizedEnvironment()
        let outPipe = Pipe()
        proc.standardOutput = outPipe
        try proc.run()
        proc.waitUntilExit()
        let data = outPipe.fileHandleForReading.readDataToEndOfFile()
        return String(data: data, encoding: .utf8) ?? ""
    }
}
