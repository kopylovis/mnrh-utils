import AppKit
import ServiceManagement

let musicID = "com.apple.Music"
let manualWindow = 2.0
var configFile = ""
var stateFile = ""

var argv = CommandLine.arguments.dropFirst().makeIterator()
while let arg = argv.next() {
    switch arg {
    case "--config": configFile = argv.next() ?? ""
    case "--state": stateFile = argv.next() ?? ""
    default: break
    }
}

let serviceCommands = ["--register", "--unregister", "--service-status"]
if let command = CommandLine.arguments.dropFirst().first(where: serviceCommands.contains) {
    let service = SMAppService.agent(plistName: (Bundle.main.bundleIdentifier ?? "com.mnrh.nomusic") + ".plist")
    do {
        if command == "--register" && service.status != .enabled { try service.register() }
        if command == "--unregister" && service.status != .notRegistered { try service.unregister() }
    } catch {
        print("error \(error.localizedDescription)")
        exit(1)
    }
    switch service.status {
    case .enabled: print("enabled")
    case .requiresApproval: print("requiresApproval")
    case .notFound: print("notFound")
    default: print("notRegistered")
    }
    exit(0)
}

if CommandLine.arguments.contains("--check") {
    print("помощник собран, следит за \(musicID)")
    exit(0)
}

func log(_ text: String) {
    let stamp = ISO8601DateFormatter().string(from: Date())
    FileHandle.standardError.write("\(stamp) \(text)\n".data(using: .utf8)!)
}

func config() -> [String: Any] {
    guard let data = FileManager.default.contents(atPath: configFile),
          let conf = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return [:] }
    return conf
}

let started = Date()
var blockedCount = 0
var allowedCount = 0
var lastBlocked: Double = 0
var decided = [pid_t: Bool]()

func writeState() {
    guard !stateFile.isEmpty else { return }
    let state: [String: Any] = ["pid": getpid(), "started": Int(started.timeIntervalSince1970),
                                "blocked": blockedCount, "allowed": allowedCount, "last_blocked": Int(lastBlocked)]
    if let data = try? JSONSerialization.data(withJSONObject: state) {
        let url = URL(fileURLWithPath: stateFile)
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? data.write(to: url, options: .atomic)
    }
}

func since(_ types: [CGEventType]) -> Double {
    types.map { CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: $0) }.min() ?? .infinity
}

func sinceClick() -> Double { since([.leftMouseDown, .leftMouseUp, .rightMouseDown]) }
func sinceKey() -> Double { since([.keyDown, .keyUp]) }
func sinceUserInput() -> Double { min(sinceClick(), sinceKey()) }

// Ручной запуск — это не просто «был ввод за 2 секунды»: щелчок по наушникам в Пункте управления
// или набор текста в редакторе тоже ввод, а Music при этом открывает система.
// Щелчок считается ручным запуском, если он не по Пункту управления, строке меню или уведомлениям
// (Dock, Launchpad, Finder, ссылка в браузере — да). Клавиши — только если за эти 2 секунды впереди
// был запускатор (Spotlight, Finder, Raycast, Alfred) или его панель ещё на экране; терминала в списке
// нет, в нём весь день печатают. Окна и их владельцы видны без особых разрешений.
let systemUI: Set<String> = ["com.apple.controlcenter", "com.apple.systemuiserver", "com.apple.notificationcenterui",
                             "com.apple.BluetoothUIServer"]
let panels: Set<String> = ["com.apple.Spotlight", "com.raycast.macos", "com.runningwithcrayons.Alfred",
                           "at.obdev.LaunchBar"]
let launchers = panels.union(["com.apple.finder", "com.apple.dock"])
var launcherSeen = Date.distantPast
var frontID = NSWorkspace.shared.frontmostApplication?.bundleIdentifier ?? ""

func onScreenWindows() -> [[String: Any]] {
    CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] ?? []
}

func ownerID(_ window: [String: Any]) -> String {
    NSRunningApplication(processIdentifier: window[kCGWindowOwnerPID as String] as? pid_t ?? 0)?.bundleIdentifier ?? ""
}

func clickTarget() -> (name: String, system: Bool) {
    guard let point = CGEvent(source: nil)?.location else { return ("?", false) }
    // Окна идут спереди назад; первое под курсором — то, по которому щёлкнули.
    for window in onScreenWindows() {
        var bounds = CGRect.zero
        guard let dict = window[kCGWindowBounds as String] as? NSDictionary,
              CGRectMakeWithDictionaryRepresentation(dict, &bounds), bounds.contains(point) else { continue }
        let owner = window[kCGWindowOwnerName as String] as? String ?? "?"
        let layer = window[kCGWindowLayer as String] as? Int ?? 0
        // Строку меню со значками рисует Window Server (уровень 24), значки приложений — уровень 25.
        return (owner, systemUI.contains(ownerID(window)) || (owner == "Window Server" && layer > 0) || layer == 25)
    }
    return ("?", false)
}

func launcherActive() -> Bool {
    launchers.contains(NSWorkspace.shared.frontmostApplication?.bundleIdentifier ?? "")
        || Date().timeIntervalSince(launcherSeen) < manualWindow
        || onScreenWindows().contains { ($0[kCGWindowLayer as String] as? Int ?? 0) > 0 && panels.contains(ownerID($0)) }
}

// Ручной ли запуск и чем он был: для решения и для лога.
func manualLaunch() -> (Bool, String) {
    let click = sinceClick(), key = sinceKey()
    if min(click, key) >= manualWindow { return (false, "") }
    if click <= key {
        let target = clickTarget()
        return (!target.system, ", щелчок по \(target.name)")
    }
    let ok = launcherActive()
    return (ok, ok ? ", клавиши в запускаторе" : ", клавиши не в запускаторе")
}

func openReplacement(_ conf: [String: Any]) {
    guard let path = conf["replacement"] as? String, !path.isEmpty,
          FileManager.default.fileExists(atPath: path) else { return }
    let url = URL(fileURLWithPath: path)
    if let id = Bundle(url: url)?.bundleIdentifier,
       !NSRunningApplication.runningApplications(withBundleIdentifier: id).isEmpty { return }
    let options = NSWorkspace.OpenConfiguration()
    options.activates = false
    NSWorkspace.shared.openApplication(at: url, configuration: options) { _, error in
        if let error = error { log("не открылся \(path): \(error.localizedDescription)") }
    }
}

func handle(_ app: NSRunningApplication?, _ when: String, sweep: Bool = false) {
    guard let app = app, app.bundleIdentifier == musicID, !app.isTerminated else { return }
    let pid = app.processIdentifier
    if decided[pid] != nil { return }
    let conf = config()
    let always = (conf["mode"] as? String) == "always"
    let idle = sinceUserInput()
    let front = NSWorkspace.shared.frontmostApplication?.localizedName ?? "?"
    let (manual, how) = sweep ? (false, "") : manualLaunch()
    let detail = "\(when), ввод \(idle < 60 ? String(format: "%.1f с", idle) : "давно") назад\(how), впереди \(front)"
    if let until = conf["paused_until"] as? Double, until > Date().timeIntervalSince1970 {
        decided[pid] = true
        log("Music открыт (\(detail)) — пауза, не трогаю")
        return
    }
    // При старте помощника и после сна Music уже открыт, и как — не узнать. Закрываем, только если он
    // открылся только что и с тех пор (и за 2 секунды до того) пользователь ничего не нажимал.
    if sweep && !always {
        let age = app.launchDate.map { Date().timeIntervalSince($0) } ?? .infinity
        if age > 10 || idle < age + manualWindow {
            decided[pid] = true
            log("Music уже работал (\(detail)) — не трогаю")
            return
        }
    }
    if !always && manual {
        decided[pid] = true
        allowedCount += 1
        log("Music открыт вручную (\(detail)) — оставил")
        writeState()
        return
    }
    decided[pid] = false
    terminate(app, conf, detail)
}

// forceTerminate может не сработать, пока Music ещё запускается: пробуем ещё несколько раз и считаем
// закрытым, только когда процесс правда завершился.
func terminate(_ app: NSRunningApplication, _ conf: [String: Any], _ detail: String, attempt: Int = 0) {
    let pid = app.processIdentifier
    if !app.isTerminated {
        if attempt >= 20 {
            log("не смог закрыть Music (\(detail), pid \(pid))")
            return
        }
        if !app.forceTerminate() && attempt > 0 && pid > 0 { kill(pid, SIGKILL) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { terminate(app, conf, detail, attempt: attempt + 1) }
        return
    }
    blockedCount += 1
    lastBlocked = Date().timeIntervalSince1970
    log("закрыл Music (\(detail), pid \(pid))")
    openReplacement(conf)
    writeState()
}

let workspace = NSWorkspace.shared.notificationCenter
for (name, when) in [(NSWorkspace.willLaunchApplicationNotification, "запуск"),
                     (NSWorkspace.didLaunchApplicationNotification, "после запуска")] {
    workspace.addObserver(forName: name, object: nil, queue: .main) { note in
        handle(note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication, when)
    }
}
workspace.addObserver(forName: NSWorkspace.didTerminateApplicationNotification, object: nil, queue: .main) { note in
    if let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication {
        decided.removeValue(forKey: app.processIdentifier)
    }
}
workspace.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { note in
    let id = (note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication)?.bundleIdentifier ?? ""
    // Запускатор мог уйти с переднего плана раньше, чем пришло уведомление о запуске Music.
    if launchers.contains(id) || launchers.contains(frontID) { launcherSeen = Date() }
    frontID = id
}
workspace.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { _ in
    NSWorkspace.shared.runningApplications.forEach { handle($0, "после сна", sweep: true) }
}
NSWorkspace.shared.runningApplications.forEach { handle($0, "при старте помощника", sweep: true) }

Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { _ in writeState() }
writeState()
log((config()["mode"] as? String) == "always" ? "слежу за Music: закрываю всегда"
    : "слежу за Music: закрываю автозапуск, ручной оставляю")

signal(SIGTERM, SIG_IGN)
let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
term.setEventHandler { exit(0) }
term.resume()

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
app.run()
