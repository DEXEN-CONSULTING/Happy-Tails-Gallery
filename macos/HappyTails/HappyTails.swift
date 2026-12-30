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
            Picker("Photos on this Mac", selection: Binding(get: { sync.mode }, set: { mode in Task { await sync.setMode(mode) } })) {
                Text("Only download, never remove anything").tag("keep")
                Text("Also remove the ones archived in Happy Tails").tag("mirror")
                Text("Only upload the camera card, keep nothing on this Mac").tag("upload")
            }
            if let folder = sync.photosFolder {
                Text("Saving to \(FileManager.default.displayName(atPath: folder.path))")
                Button("Open the photos folder") { NSWorkspace.shared.open(folder) }
            }
            Button("Choose the photos folder…") { sync.chooseFolder() }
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
            Text("In Happy Tails, open the menu, choose Computer sync and add this Mac. Then click Connect this computer on that page, or paste the link here.")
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

struct HTTPFailure: Error {
    let code: Int
}

struct CardStamp: Equatable, Sendable {
    let size: Int
    let modified: Date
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
    @Published var photosFolder = UserDefaults.standard.string(forKey: "photosFolder").map { URL(fileURLWithPath: $0, isDirectory: true) }
    @Published var opensAtLogin = SMAppService.mainApp.status == .enabled

    let supportFolder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Happy Tails", isDirectory: true)
    private var timer: Timer?
    private var lastSync: Date?
    private var count = 0
    private var changes = 0
    private var problem = ""
    private var spaceWarned = false
    private var waitingCards: Set<String> = []
    private var pendingMode: String? { UserDefaults.standard.string(forKey: "pendingMode") }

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
        Task { await syncAndAskFolder() }
    }

    func connect(link: String) {
        guard let parts = URLComponents(string: link.trimmingCharacters(in: .whitespacesAndNewlines)), parts.scheme == "happytails",
              let server = parts.queryItems?.first(where: { $0.name == "server" })?.value, server.hasPrefix("https://") || server.hasPrefix("http://"),
              let token = parts.queryItems?.first(where: { $0.name == "token" })?.value, !token.isEmpty else {
            connectError = "That link doesn't look right. Copy it again from the Computer sync page."
            return
        }
        connectError = ""
        UserDefaults.standard.set(server.trimmingCharacters(in: CharacterSet(charactersIn: "/")), forKey: "server")
        UserDefaults.standard.set(token, forKey: "token")
        UserDefaults.standard.removeObject(forKey: "pendingMode")
        changes += 1
        if SMAppService.mainApp.status != .enabled { setOpensAtLogin(true) }
        refreshStatus()
        NSApp.windows.filter { $0.title == "Connect Happy Tails" }.forEach { $0.close() }
        Task { await syncAndAskFolder() }
    }

    private func syncAndAskFolder() async {
        await syncNow()
        if connected, !busy, photosFolder == nil, mode != "upload" { chooseFolder() }
    }

    func chooseFolder() {
        NSApp.activate(ignoringOtherApps: true)
        let panel = NSOpenPanel()
        panel.title = "Happy Tails"
        panel.message = "Choose the folder where Happy Tails saves every photo. The files already in it are not touched."
        panel.prompt = "Save photos here"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.directoryURL = photosFolder ?? FileManager.default.urls(for: .picturesDirectory, in: .userDomainMask).first
        guard panel.runModal() == .OK, let folder = panel.url else { return }
        photosFolder = folder
        changes += 1
        spaceWarned = false
        UserDefaults.standard.set(folder.path, forKey: "photosFolder")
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
        changes += 1
        UserDefaults.standard.set(value, forKey: "mode")
        UserDefaults.standard.set(value, forKey: "pendingMode")
        _ = await sendPendingMode()
        await syncNow()
    }

    private func sendPendingMode() async -> Bool {
        guard let pending = pendingMode else { return true }
        guard let text = try? await call("sync/mode", form: ["mode": pending]),
              let answer = (try? JSONSerialization.jsonObject(with: Data(text.utf8))) as? [String: String],
              answer["mode"] == pending else { return pendingMode == nil }
        if pendingMode == pending { UserDefaults.standard.removeObject(forKey: "pendingMode") }
        return pendingMode == nil
    }

    func refreshStatus() {
        if !connected {
            status = "Not connected"
        } else if !problem.isEmpty {
            status = problem
        } else if mode == "upload" {
            status = "Ready · put in a camera card"
        } else if let lastSync {
            status = "Synced \(RelativeDateTimeFormatter().localizedString(for: lastSync, relativeTo: Date())) · \(count) photos"
        } else {
            status = "Connected"
        }
    }

    func syncNow() async {
        guard connected, !busy else { return }
        busy = true
        problem = ""
        let activity = ProcessInfo.processInfo.beginActivity(options: .userInitiated, reason: "Downloading photos from Happy Tails")
        defer { busy = false; ProcessInfo.processInfo.endActivity(activity); refreshStatus() }
        await uploadStaged(askToErase: [:])
        guard await sendPendingMode() else {
            problem = "Can't reach Happy Tails right now"
            return
        }
        let started = changes
        status = "Checking for new photos…"
        guard let text = try? await call("sync/manifest?layout=flat"), text.hasSuffix("\n") else {
            problem = "Can't reach Happy Tails right now"
            return
        }
        let rows = text.split(separator: "\n").map { $0.split(separator: "\t", omittingEmptySubsequences: false).map(String.init) }
        guard rows.last?.first == "end", let first = rows.first, first.first == "mode", first.count >= 2 else { return }
        guard started == changes else {
            Task { await syncNow() }
            return
        }
        mode = first[1]
        UserDefaults.standard.set(mode, forKey: "mode")
        if mode == "upload" { return }
        guard first.last == "flat" else {
            problem = "Happy Tails is being updated. This Mac will try again by itself."
            return
        }
        guard let folder = photosFolder else {
            problem = "Choose the photos folder to start"
            return
        }
        guard let saved = await Task.detached(operation: { Sync.savedPhotos(in: folder) }).value else {
            problem = "Can't open the folder \(folder.lastPathComponent). Connect its disk or choose the folder again."
            return
        }
        var wanted: Set<String> = []
        var missing: [(key: String, name: String, item: String, size: Int64)] = []
        for row in rows.dropFirst().dropLast() where row.count == 3 {
            guard let key = Sync.photoKey(row[0]), wanted.insert(key).inserted, saved[key] == nil else { continue }
            missing.append((key, row[0], row[1], Int64(row[2]) ?? 0))
        }
        let needed = missing.reduce(0) { $0 + $1.size }
        let space = try? folder.resourceValues(forKeys: [.volumeAvailableCapacityKey, .volumeAvailableCapacityForImportantUsageKey])
        let free = max(space?.volumeAvailableCapacityForImportantUsage ?? 0, Int64(space?.volumeAvailableCapacity ?? 0))
        if !missing.isEmpty, space != nil, needed + 2_000_000_000 > free {
            problem = "Not enough space: \(missing.count) photos need \(needed.formatted(.byteCount(style: .file))) and \(free.formatted(.byteCount(style: .file))) are free"
            if !spaceWarned { notify("\(problem). Nothing was downloaded. Make room or choose a folder on another disk.") }
            spaceWarned = true
            return
        }
        var known = Set((try? String(contentsOf: knownFile, encoding: .utf8))?.split(separator: "\n").map(String.init) ?? [])
        var added = 0
        for (index, photo) in missing.enumerated() {
            guard started == changes else { break }
            status = "Downloading \(index + 1) of \(missing.count)…"
            if await download(item: photo.item, size: photo.size, to: folder.appendingPathComponent(photo.name)) {
                known.insert(photo.key)
                added += 1
            } else if !FileManager.default.fileExists(atPath: folder.path) {
                break
            }
            if index % 25 == 0 { try? known.sorted().joined(separator: "\n").write(to: knownFile, atomically: true, encoding: .utf8) }
        }
        try? known.sorted().joined(separator: "\n").write(to: knownFile, atomically: true, encoding: .utf8)
        guard started == changes else {
            Task { await syncNow() }
            return
        }
        if mode == "mirror", !wanted.isEmpty {
            for (key, file) in saved where known.contains(key) && !wanted.contains(key) {
                try? FileManager.default.trashItem(at: file, resultingItemURL: nil)
            }
        }
        let failed = missing.count - added
        count = wanted.count - failed
        lastSync = Date()
        if failed > 0 { problem = "\(failed) photo\(failed == 1 ? "" : "s") could not download. This Mac will try again by itself." }
        _ = try? await call("sync/report", form: ["have": "\(count)", "failed": "\(failed)"])
        if added > 0 { notify("\(added) new photo\(added == 1 ? "" : "s") in \(folder.lastPathComponent)") }
    }

    nonisolated static func photoKey(_ name: String) -> String? {
        name.wholeMatch(of: #/\.?\d{4}-\d{2}-\d{2} \d{2}\.\d{2}\.\d{2} ([0-9a-f]{12})\.[a-z0-9]+(?:\.icloud)?/#).map { String($0.1) }
    }

    nonisolated static func savedPhotos(in folder: URL) -> [String: URL]? {
        guard (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) != nil,
              let files = FileManager.default.enumerator(at: folder, includingPropertiesForKeys: nil, options: [.skipsPackageDescendants]) else { return nil }
        var saved: [String: URL] = [:]
        for case let file as URL in files {
            if let key = photoKey(file.lastPathComponent) { saved[key] = file }
        }
        return saved
    }

    func importCards() async {
        for volume in FileManager.default.mountedVolumeURLs(includingResourceValuesForKeys: nil, options: [.skipHiddenVolumes]) ?? [] {
            await importCard(volume)
        }
    }

    func importCard(_ volume: URL) async {
        let camera = volume.appendingPathComponent("DCIM", isDirectory: true)
        guard connected, FileManager.default.fileExists(atPath: camera.path), !waitingCards.contains(volume.path) else { return }
        waitingCards.insert(volume.path)
        defer { waitingCards.remove(volume.path) }
        while busy {
            guard mode == "upload" else { return }
            try? await Task.sleep(nanoseconds: 1_000_000_000)
        }
        guard connected, FileManager.default.fileExists(atPath: camera.path) else { return }
        if mode == "upload" {
            await uploadCard(camera)
        } else if await copyCard(camera) {
            await syncNow()
        }
    }

    func cardPhotos(_ camera: URL) -> [URL] {
        (FileManager.default.enumerator(at: camera, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles])?.allObjects as? [URL] ?? [])
            .filter { ["jpg", "jpeg", "png"].contains($0.pathExtension.lowercased()) }
    }

    private func copyCard(_ camera: URL) async -> Bool {
        busy = true
        defer { busy = false; refreshStatus() }
        status = "Reading the camera card…"
        let photos = cardPhotos(camera)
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
        if photos.isEmpty {
            try? FileManager.default.removeItem(at: batch)
            notify("The camera card has no photos")
            return false
        }
        await uploadStaged(askToErase: copies.count == photos.count ? copies : [:])
        return true
    }

    private func uploadCard(_ camera: URL) async {
        busy = true
        defer { busy = false; refreshStatus() }
        status = "Reading the camera card…"
        let photos = cardPhotos(camera)
        if photos.isEmpty {
            notify("The camera card has no photos")
            return
        }
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "Upload \(photos.count) photo\(photos.count == 1 ? "" : "s") and empty the card?"
        alert.informativeText = "Photos go straight from the card to Happy Tails. Nothing is copied to this Mac. The card is emptied only when every photo is confirmed. Videos and other files stay on the card."
        alert.addButton(withTitle: "Upload and empty the card")
        alert.addButton(withTitle: "Not now")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        do {
            try await sendCard(photos, camera: camera)
        } catch let failure as HTTPFailure where failure.code == 401 {
            notify("This Mac isn't connected anymore. Connect it again. Nothing was erased.")
        } catch {
            notify("Can't reach Happy Tails right now, or the card was taken out. Nothing was erased. Try again in a moment: it continues where it left off.")
        }
    }

    private func sendCard(_ photos: [URL], camera: URL) async throws {
        var stamps: [URL: CardStamp] = [:]
        var byPhoto: [URL: String] = [:]
        var hashes: [String: URL] = [:]
        for (index, photo) in photos.enumerated() {
            status = "Reading \(index + 1) of \(photos.count) from the card…"
            stamps[photo] = stamp(photo)
            if let hash = await Task.detached(operation: { Sync.hash(of: photo) }).value {
                byPhoto[photo] = hash
                if hashes[hash] == nil { hashes[hash] = photo }
            } else {
                try stillThere(camera)
            }
        }
        let present = try await confirmedHashes(Array(hashes.keys))
        let waiting = hashes.filter { !present.contains($0.key) }
        var damaged: Set<String> = []
        for (index, entry) in waiting.enumerated() {
            status = "Uploading \(index + 1) of \(waiting.count) to Happy Tails…"
            var code = 0
            for attempt in 0..<3 {
                if attempt > 0 { try? await Task.sleep(nanoseconds: UInt64(attempt) * 2_000_000_000) }
                code = await send(entry.value)
                if code == 200 || code == 400 || code == 401 { break }
            }
            if code == 401 { throw HTTPFailure(code: code) }
            if code == 400 {
                damaged.insert(entry.key)
            } else if code != 200 {
                try stillThere(camera)
                _ = try await confirmedHashes([])
            }
        }
        status = "Checking that Happy Tails has every photo…"
        let confirmed = try await confirmedHashes(Array(hashes.keys))
        var missing: [String] = []
        var unreadable: [String] = []
        for photo in photos {
            guard let hash = byPhoto[photo] else {
                unreadable.append(photo.lastPathComponent)
                continue
            }
            if confirmed.contains(hash) { continue }
            if damaged.contains(hash) {
                unreadable.append(photo.lastPathComponent)
            } else {
                missing.append(photo.lastPathComponent)
            }
        }
        if !missing.isEmpty || !unreadable.isEmpty {
            var parts: [String] = []
            if !missing.isEmpty {
                parts.append("\(missing.count) photo\(missing.count == 1 ? "" : "s") didn't make it to Happy Tails (\(names(missing))), so nothing was erased. Try again in a moment: it continues where it left off.")
            }
            if !unreadable.isEmpty {
                parts.append("\(unreadable.count) photo\(unreadable.count == 1 ? " is" : "s are") damaged or unreadable (\(names(unreadable)))\(missing.isEmpty ? ", so nothing was erased" : ""). Take \(unreadable.count == 1 ? "it" : "them") off the card by hand, then try again.")
            }
            notify(parts.joined(separator: " "))
            return
        }
        try stillThere(camera)
        guard Set(cardPhotos(camera)) == Set(photos), photos.allSatisfy({ stamps[$0] != nil && stamp($0) == stamps[$0] }) else {
            notify("The card changed while uploading, so nothing was erased. Try again: it continues where it left off.")
            return
        }
        var erased = 0
        for photo in photos where (try? FileManager.default.removeItem(at: photo)) != nil { erased += 1 }
        let locked = photos.count - erased
        let others = (FileManager.default.enumerator(at: camera, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles])?.allObjects as? [URL] ?? [])
            .filter { !$0.hasDirectoryPath && !["jpg", "jpeg", "png"].contains($0.pathExtension.lowercased()) }.count
        var parts = ["\(erased) photo\(erased == 1 ? " is" : "s are") in Happy Tails and erased from the card."]
        if locked > 0 { parts.append("\(locked) \(locked == 1 ? "is" : "are") protected, so \(locked == 1 ? "it stays" : "they stay") on the card.") }
        if others > 0 { parts.append("\(others) other file\(others == 1 ? " stays" : "s, like videos, stay") on the card.") }
        notify(parts.joined(separator: " "))
    }

    private func stamp(_ file: URL) -> CardStamp? {
        guard let values = try? FileManager.default.attributesOfItem(atPath: file.path),
              let size = values[.size] as? Int, let modified = values[.modificationDate] as? Date else { return nil }
        return CardStamp(size: size, modified: modified)
    }

    private func stillThere(_ camera: URL) throws {
        guard FileManager.default.fileExists(atPath: camera.path) else { throw CocoaError(.fileNoSuchFile) }
    }

    private func names(_ list: [String]) -> String {
        list.prefix(3).joined(separator: ", ") + (list.count > 3 ? "…" : "")
    }

    private func confirmedHashes(_ hashes: [String]) async throws -> Set<String> {
        var attempt = 1
        while true {
            do {
                let text = try await call("sync/check", form: ["hashes": hashes.joined(separator: "\n")])
                return Set(text.split(separator: "\n").map(String.init))
            } catch {
                if attempt == 3 || (error as? HTTPFailure)?.code == 401 { throw error }
                try? await Task.sleep(nanoseconds: UInt64(attempt) * 2_000_000_000)
                attempt += 1
            }
        }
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
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else { throw HTTPFailure(code: code) }
        return String(decoding: data, as: UTF8.self)
    }

    func download(item: String, size: Int64, to destination: URL) async -> Bool {
        guard let link = try? await call("sync/file/\(item)"), let url = URL(string: link.trimmingCharacters(in: .whitespacesAndNewlines)),
              let result = try? await URLSession.shared.download(from: url), (result.1 as? HTTPURLResponse)?.statusCode == 200 else { return false }
        let part = destination.deletingLastPathComponent().appendingPathComponent(".\(destination.lastPathComponent).happytails")
        defer {
            try? FileManager.default.removeItem(at: result.0)
            try? FileManager.default.removeItem(at: part)
        }
        guard let bytes = (try? FileManager.default.attributesOfItem(atPath: result.0.path))?[.size] as? Int64, size == 0 || bytes == size else { return false }
        try? FileManager.default.removeItem(at: part)
        guard (try? FileManager.default.moveItem(at: result.0, to: part)) != nil else { return false }
        return (try? FileManager.default.moveItem(at: part, to: destination)) != nil
    }

    func upload(_ file: URL) async -> Bool {
        await send(file) == 200
    }

    func send(_ file: URL) async -> Int {
        guard let data = try? Data(contentsOf: file) else { return 0 }
        let boundary = "HappyTails\(UUID().uuidString)"
        var request = URLRequest(url: URL(string: "\(server)/sync/upload")!, timeoutInterval: 600)
        request.httpMethod = "POST"
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        let name = file.lastPathComponent.replacingOccurrences(of: "\"", with: "")
        var body = Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(name)\"\r\nContent-Type: image/jpeg\r\n\r\n".utf8)
        body.append(data)
        body.append(Data("\r\n--\(boundary)--\r\n".utf8))
        guard let result = try? await URLSession.shared.upload(for: request, from: body) else { return 0 }
        return (result.1 as? HTTPURLResponse)?.statusCode ?? 0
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
