import AppKit
import CryptoKit
import ServiceManagement
import SwiftUI
import UserNotifications

@main
struct HappyTailsApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var sync = Sync.shared

    var body: some Scene {
        MenuBarExtra {
            MenuView().environmentObject(sync)
        } label: {
            if sync.busy {
                Image(systemName: "arrow.triangle.2.circlepath")
            } else {
                Image(nsImage: Sync.menuIcon)
            }
        }
        Window("Connect Happy Tails", id: "connect") {
            ConnectView().environmentObject(sync)
        }
        .windowResizability(.contentSize)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationWillFinishLaunching(_ notification: Notification) {
        NSAppleEventManager.shared().setEventHandler(self, andSelector: #selector(openLink(_:reply:)), forEventClass: AEEventClass(kInternetEventClass), andEventID: AEEventID(kAEGetURL))
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
        Task { @MainActor in Sync.shared.start() }
    }

    @objc func openLink(_ event: NSAppleEventDescriptor, reply: NSAppleEventDescriptor) {
        guard let text = event.paramDescriptor(forKeyword: keyDirectObject)?.stringValue else { return }
        Task { @MainActor in Sync.shared.connect(link: text) }
    }
}

struct MenuView: View {
    @EnvironmentObject var sync: Sync
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Text(sync.status)
        if sync.connected {
            Button("Sync now") { Task { await sync.syncNow() } }.disabled(sync.busy)
            Picker("When a photo is archived", selection: Binding(get: { sync.mode }, set: { mode in Task { await sync.setMode(mode) } })) {
                Text("Keep everything on this Mac").tag("keep")
                Text("Remove it from this Mac too").tag("mirror")
            }
            Button("Open the photos folder") { NSWorkspace.shared.open(sync.photosFolder) }
            Button("Import the camera card") { Task { await sync.importCards() } }.disabled(sync.busy)
            Toggle("Open at login", isOn: Binding(get: { sync.opensAtLogin }, set: { sync.setOpensAtLogin($0) }))
        }
        Divider()
        Button(sync.connected ? "Connect to another Happy Tails…" : "Connect…") {
            openWindow(id: "connect")
            NSApp.activate(ignoringOtherApps: true)
        }
        Button("Quit Happy Tails") { NSApp.terminate(nil) }
    }
}

struct ConnectView: View {
    @EnvironmentObject var sync: Sync
    @Environment(\.dismiss) private var dismiss
    @State private var link = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Connect this Mac").font(.title2).bold().foregroundStyle(Sync.forest)
            Text("In Happy Tails, open the menu, choose Mac sync and add this Mac. Then click Connect this Mac on that page, or paste the link here.")
                .fixedSize(horizontal: false, vertical: true)
            TextField("happytails://connect?…", text: $link)
                .textFieldStyle(.roundedBorder)
            if !sync.connectError.isEmpty {
                Text(sync.connectError).foregroundStyle(.red)
            }
            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                Button("Connect") {
                    sync.connect(link: link)
                    if sync.connectError.isEmpty { dismiss() }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 440)
        .tint(Sync.forest)
        .background(Sync.cream)
    }
}

@MainActor
final class Sync: ObservableObject {
    static let shared = Sync()
    static let forest = Color(red: 0x2F / 255, green: 0x4A / 255, blue: 0x3C / 255)
    static let cream = Color(red: 0xF7 / 255, green: 0xF3 / 255, blue: 0xEC / 255)
    static let menuIcon: NSImage = {
        let image = NSImage(named: "menubarTemplate") ?? NSImage(systemSymbolName: "pawprint.fill", accessibilityDescription: "Happy Tails") ?? NSImage()
        image.isTemplate = true
        return image
    }()

    @Published var status = "Not connected"
    @Published var busy = false
    @Published var mode = UserDefaults.standard.string(forKey: "mode") ?? "keep"
    @Published var connectError = ""
    @Published var opensAtLogin = SMAppService.mainApp.status == .enabled

    let photosFolder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Pictures/Happy Tails", isDirectory: true)
    let supportFolder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Happy Tails", isDirectory: true)
    private var timer: Timer?
    private var lastSync: Date?
    private var count = 0

    var server: String { UserDefaults.standard.string(forKey: "server") ?? "" }
    var token: String { UserDefaults.standard.string(forKey: "token") ?? "" }
    var connected: Bool { !server.isEmpty && !token.isEmpty }
    var stagingFolder: URL { supportFolder.appendingPathComponent("Camera upload", isDirectory: true) }
    var knownFile: URL { supportFolder.appendingPathComponent("downloaded.txt") }

    func start() {
        try? FileManager.default.createDirectory(at: supportFolder, withIntermediateDirectories: true)
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didMountNotification, object: nil, queue: .main) { note in
            guard let volume = note.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL else { return }
            Task { @MainActor in await Sync.shared.importCard(volume) }
        }
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in await Sync.shared.syncNow() }
        }
        timer = Timer.scheduledTimer(withTimeInterval: 900, repeats: true) { _ in
            Task { @MainActor in await Sync.shared.syncNow() }
        }
        refreshStatus()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
            if Sync.shared.connected { NSApp.windows.filter { $0.title == "Connect Happy Tails" }.forEach { $0.close() } }
        }
        Task { await syncNow() }
    }

    func connect(link: String) {
        guard let parts = URLComponents(string: link.trimmingCharacters(in: .whitespacesAndNewlines)), parts.scheme == "happytails",
              let server = parts.queryItems?.first(where: { $0.name == "server" })?.value, server.hasPrefix("https://") || server.hasPrefix("http://"),
              let token = parts.queryItems?.first(where: { $0.name == "token" })?.value, !token.isEmpty else {
            connectError = "That link doesn't look right. Copy it again from the Mac sync page."
            return
        }
        connectError = ""
        UserDefaults.standard.set(server.trimmingCharacters(in: CharacterSet(charactersIn: "/")), forKey: "server")
        UserDefaults.standard.set(token, forKey: "token")
        if SMAppService.mainApp.status != .enabled { setOpensAtLogin(true) }
        refreshStatus()
        NSApp.windows.filter { $0.title == "Connect Happy Tails" }.forEach { $0.close() }
        Task { await syncNow() }
    }

    func setOpensAtLogin(_ on: Bool) {
        if on {
            try? SMAppService.mainApp.register()
        } else {
            try? SMAppService.mainApp.unregister()
        }
        opensAtLogin = SMAppService.mainApp.status == .enabled
    }

    func setMode(_ value: String) async {
        mode = value
        UserDefaults.standard.set(value, forKey: "mode")
        _ = try? await call("sync/mode", form: ["mode": value])
        await syncNow()
    }

    func refreshStatus() {
        if !connected {
            status = "Not connected"
        } else if let lastSync {
            status = "Synced \(RelativeDateTimeFormatter().localizedString(for: lastSync, relativeTo: Date())) · \(count) photos"
        } else {
            status = "Connected"
        }
    }

    func syncNow() async {
        guard connected, !busy else { return }
        busy = true
        defer { busy = false; refreshStatus() }
        await uploadStaged(askToErase: [:])
        status = "Checking for new photos…"
        guard let text = try? await call("sync/manifest"), text.hasSuffix("\n") else {
            status = "Can't reach Happy Tails right now"
            return
        }
        let rows = text.split(separator: "\n").map { $0.split(separator: "\t", omittingEmptySubsequences: false).map(String.init) }
        guard rows.last?.first == "end", rows.first?.first == "mode", rows.first?.count == 2 else { return }
        mode = rows[0][1]
        UserDefaults.standard.set(mode, forKey: "mode")
        let items = rows.dropFirst().dropLast().filter { $0.count == 2 && !$0[0].isEmpty && !$0[0].hasPrefix("/") && !$0[0].contains("..") }
        let wanted = Set(items.map { $0[0] })
        var known = Set((try? String(contentsOf: knownFile, encoding: .utf8))?.split(separator: "\n").map(String.init) ?? [])
        let missing = items.filter { !FileManager.default.fileExists(atPath: photosFolder.appendingPathComponent($0[0]).path) }
        var added = 0
        var failed = 0
        for (index, item) in missing.enumerated() {
            status = "Downloading \(index + 1) of \(missing.count)…"
            if await download(item: item[1], to: photosFolder.appendingPathComponent(item[0])) {
                known.insert(item[0])
                added += 1
            } else {
                failed += 1
            }
            if index % 25 == 0 { try? known.sorted().joined(separator: "\n").write(to: knownFile, atomically: true, encoding: .utf8) }
        }
        if !wanted.isEmpty {
            for path in known.subtracting(wanted) where mode == "mirror" || path.hasPrefix("Not sorted yet/") {
                try? FileManager.default.removeItem(at: photosFolder.appendingPathComponent(path))
                known.remove(path)
                let folder = photosFolder.appendingPathComponent(path).deletingLastPathComponent()
                if (try? FileManager.default.contentsOfDirectory(atPath: folder.path))?.isEmpty == true { try? FileManager.default.removeItem(at: folder) }
            }
        }
        try? known.sorted().joined(separator: "\n").write(to: knownFile, atomically: true, encoding: .utf8)
        count = wanted.count
        lastSync = Date()
        _ = try? await call("sync/report", form: ["have": "\(wanted.count)", "failed": "\(failed)"])
        if added > 0 { notify("\(added) new photo\(added == 1 ? "" : "s") in Happy Tails") }
    }

    func importCards() async {
        for volume in FileManager.default.mountedVolumeURLs(includingResourceValuesForKeys: nil, options: [.skipHiddenVolumes]) ?? [] {
            await importCard(volume)
        }
    }

    func importCard(_ volume: URL) async {
        let camera = volume.appendingPathComponent("DCIM", isDirectory: true)
        guard connected, FileManager.default.fileExists(atPath: camera.path), !busy else { return }
        busy = true
        status = "Reading the camera card…"
        let photos = (FileManager.default.enumerator(at: camera, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles])?.allObjects as? [URL] ?? [])
            .filter { ["jpg", "jpeg", "png"].contains($0.pathExtension.lowercased()) }
        let batch = stagingFolder.appendingPathComponent(ISO8601DateFormatter().string(from: Date()).replacingOccurrences(of: ":", with: "."), isDirectory: true)
        try? FileManager.default.createDirectory(at: batch, withIntermediateDirectories: true)
        var copies: [String: URL] = [:]
        for (index, photo) in photos.enumerated() {
            status = "Copying \(index + 1) of \(photos.count) from the card…"
            let copy = batch.appendingPathComponent("\(index)-\(photo.lastPathComponent)")
            if (try? FileManager.default.copyItem(at: photo, to: copy)) != nil, let hash = await Task.detached(operation: { Sync.hash(of: copy) }).value {
                copies[hash] = photo
            }
        }
        busy = false
        if photos.isEmpty {
            try? FileManager.default.removeItem(at: batch)
            notify("The camera card has no photos")
            return
        }
        busy = true
        await uploadStaged(askToErase: copies.count == photos.count ? copies : [:])
        busy = false
        refreshStatus()
        await syncNow()
    }

    func uploadStaged(askToErase card: [String: URL]) async {
        let files = (FileManager.default.enumerator(at: stagingFolder, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles])?.allObjects as? [URL] ?? [])
            .filter { !$0.hasDirectoryPath }
        guard !files.isEmpty else { return }
        var hashes: [String: URL] = [:]
        for file in files {
            if let hash = await Task.detached(operation: { Sync.hash(of: file) }).value, hashes[hash] == nil { hashes[hash] = file }
        }
        let present = Set(((try? await call("sync/check", form: ["hashes": hashes.keys.joined(separator: "\n")])) ?? "").split(separator: "\n").map(String.init))
        let waiting = hashes.filter { !present.contains($0.key) }
        for (index, entry) in waiting.enumerated() {
            status = "Uploading \(index + 1) of \(waiting.count) to Happy Tails…"
            _ = await upload(entry.value)
        }
        let confirmed = Set(((try? await call("sync/check", form: ["hashes": hashes.keys.joined(separator: "\n")])) ?? "").split(separator: "\n").map(String.init))
        for (hash, file) in hashes where confirmed.contains(hash) {
            try? FileManager.default.removeItem(at: file)
        }
        for folder in (try? FileManager.default.contentsOfDirectory(at: stagingFolder, includingPropertiesForKeys: nil)) ?? [] {
            if (try? FileManager.default.contentsOfDirectory(atPath: folder.path))?.isEmpty == true { try? FileManager.default.removeItem(at: folder) }
        }
        let left = hashes.count - confirmed.intersection(hashes.keys).count
        if left > 0 {
            notify("\(left) photo\(left == 1 ? "" : "s") from the camera are still waiting to upload. The card was not erased.")
            return
        }
        notify("All \(hashes.count) photos from the camera are in Happy Tails")
        guard !card.isEmpty, Set(card.keys).isSubset(of: confirmed) else { return }
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "All \(card.count) photos from the camera card are safely in Happy Tails."
        alert.informativeText = "Do you want to erase them from the card to make room? Only these photos are erased. Videos and other files stay on the card."
        alert.addButton(withTitle: "Keep on the card")
        alert.addButton(withTitle: "Erase from the card")
        if alert.runModal() == .alertSecondButtonReturn {
            var erased = 0
            for photo in card.values where (try? FileManager.default.removeItem(at: photo)) != nil { erased += 1 }
            notify("Erased \(erased) photo\(erased == 1 ? "" : "s") from the card. You can take it out.")
        }
    }

    func call(_ path: String, form: [String: String]? = nil) async throws -> String {
        var request = URLRequest(url: URL(string: "\(server)/\(path)")!, timeoutInterval: 300)
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        if let form {
            request.httpMethod = "POST"
            request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
            var allowed = CharacterSet.alphanumerics
            allowed.insert(charactersIn: "-._~")
            request.httpBody = form.map { "\($0.key)=\($0.value.addingPercentEncoding(withAllowedCharacters: allowed) ?? "")" }.joined(separator: "&").data(using: .utf8)
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        return String(decoding: data, as: UTF8.self)
    }

    func download(item: String, to destination: URL) async -> Bool {
        guard let link = try? await call("sync/file/\(item)"), let url = URL(string: link.trimmingCharacters(in: .whitespacesAndNewlines)),
              let result = try? await URLSession.shared.download(from: url), (result.1 as? HTTPURLResponse)?.statusCode == 200 else { return false }
        try? FileManager.default.createDirectory(at: destination.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? FileManager.default.removeItem(at: destination)
        return (try? FileManager.default.moveItem(at: result.0, to: destination)) != nil
    }

    func upload(_ file: URL) async -> Bool {
        guard let data = try? Data(contentsOf: file) else { return false }
        let boundary = "HappyTails\(UUID().uuidString)"
        var request = URLRequest(url: URL(string: "\(server)/sync/upload")!, timeoutInterval: 600)
        request.httpMethod = "POST"
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        let name = file.lastPathComponent.replacingOccurrences(of: "\"", with: "")
        var body = Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(name)\"\r\nContent-Type: image/jpeg\r\n\r\n".utf8)
        body.append(data)
        body.append(Data("\r\n--\(boundary)--\r\n".utf8))
        guard let result = try? await URLSession.shared.upload(for: request, from: body) else { return false }
        return (result.1 as? HTTPURLResponse)?.statusCode == 200
    }

    nonisolated static func hash(of file: URL) -> String? {
        guard let data = try? Data(contentsOf: file, options: .mappedIfSafe) else { return nil }
        return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    func notify(_ text: String) {
        let content = UNMutableNotificationContent()
        content.title = "Happy Tails"
        content.body = text
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
    }
}
