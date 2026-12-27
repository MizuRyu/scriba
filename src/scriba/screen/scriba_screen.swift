import AppKit
import ImageIO
import ScreenCaptureKit
import Vision

struct Failure: Error {
    let message: String
    init(_ message: String) { self.message = message }
}

struct Window: Decodable {
    let id: UInt32
    let bundle, title: String
    let width, height: Int

    var app: String? {
        let t = title.lowercased()
        func has(_ words: [String]) -> Bool { words.contains { t.contains($0) } }
        func mainWindow() -> Bool {
            has(["chat", "チャット", "calendar", "カレンダー", "activity", "アクティビティ", "channel", "チャネル"])
                || ["teams", "calls", "通話", "チーム", "files", "ファイル"].contains(
                    t.prefix { $0 != "|" }.trimmingCharacters(in: .whitespaces))
        }
        func call() -> Bool {
            t.hasPrefix("call ") || has(["meeting", "会議", "通話", " call", "定例", "ミーティング"])
        }
        func teamsSuffix() -> Bool {
            let parts = t.components(separatedBy: " | ")
            return parts.count > 1 && (
                parts.last == "microsoft teams" ||
                parts.last?.contains("@") == true
            )
        }
        switch bundle {
        case "com.microsoft.teams", "com.microsoft.teams2":
            return !mainWindow() && (call() || teamsSuffix()) ? "teams" : nil
        case "com.google.Chrome", "com.microsoft.edgemac", "com.citrolabs.ego.lite":
            if ["google meet - ", "meet.google.com/", "meet - ", "meet – ", "meet − "].contains(where: t.hasPrefix)
                || t.hasSuffix(" - google meet") { return "meet" }
            if has(["microsoft teams", "teams.microsoft.com", "teams meeting", "teams 会議"]) && !mainWindow() && call() {
                return "teams"
            }
        case "us.zoom.xos":
            if call() || has(["zoom webinar", "zoom ウェビナー"]) { return "zoom" }
        default: break
        }
        return nil
    }

    var eligible: Bool { app != nil && width >= 480 && height >= 270 }

    func valid(_ attributes: [String: Any], pid: pid_t) -> Bool {
        guard attributes[kCGWindowNumber as String] as? UInt32 == id,
              attributes[kCGWindowOwnerPID as String] as? pid_t == pid,
              attributes[kCGWindowLayer as String] as? Int == 0,
              attributes[kCGWindowIsOnscreen as String] as? Bool == true,
              let name = attributes[kCGWindowName as String] as? String,
              let bounds = attributes[kCGWindowBounds as String] as? [String: Any],
              let w = bounds["Width"] as? NSNumber, let h = bounds["Height"] as? NSNumber
        else { return false }
        return name == title && w.intValue == width && h.intValue == height
    }
}

struct Target {
    let window: Window
    let pid: pid_t
    let filter: SCContentFilter

    static func select() async throws -> Target? {
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        return autoreleasepool {
            var best: (Window, SCWindow, pid_t)?
            for item in content.windows {
                guard item.windowLayer == 0, item.isOnScreen,
                      let owner = item.owningApplication, let title = item.title else { continue }
                let info = Window(id: item.windowID, bundle: owner.bundleIdentifier, title: title,
                                  width: Int(item.frame.width), height: Int(item.frame.height))
                guard info.eligible else { continue }
                if let (prior, _, _) = best, prior.width * prior.height >= info.width * info.height { continue }
                best = (info, item, owner.processID)
            }
            guard let (info, item, pid) = best else { return nil }
            return Target(window: info, pid: pid, filter: SCContentFilter(desktopIndependentWindow: item))
        }
    }

    func valid() -> Bool {
        autoreleasepool {
            // CoreGraphics の ID 配列は CFNumber ではなく ID の値を直接格納する。
            var value = UnsafeRawPointer(bitPattern: UInt(window.id))
            guard let ids = CFArrayCreate(nil, &value, 1, nil),
                  let rows = CGWindowListCreateDescriptionFromArray(ids) as? [[String: Any]],
                  let row = rows.first
            else { return false }
            return window.valid(row, pid: pid)
        }
    }

    func capture<T>(width: Int, process: (CGImage) throws -> T) async throws -> T? {
        guard valid() else { return nil }
        let config = SCStreamConfiguration()
        config.width = min(width, Int(Double(window.width) * Double(filter.pointPixelScale)))
        config.height = max(1, config.width * window.height / window.width)
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        config.includeChildWindows = false
        guard let image = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config),
              width == 320 || valid() else { return nil }
        return try autoreleasepool { try process(image) }
    }

    func poll(_ slides: inout Slides, at time: Double) async throws -> Bool {
        guard let app = window.app, let low = try await capture(width: 320, process: Signature.init)
        else { return false }
        guard let event = try slides.observe(low, app: app, at: time) else { return true }
        return try await capture(width: 1920) { image in
            try slides.save(image, matching: low, event: event)
        } != nil
    }
}

struct Signature {
    private var rgb = [UInt8](repeating: 0, count: 64 * 36 * 4)

    init(_ image: CGImage) throws {
        let rect = CGRect(x: 0, y: 0, width: image.width, height: image.height)
        let center = rect.insetBy(dx: rect.width * 0.08, dy: rect.height * 0.08)
        try rgb.withUnsafeMutableBytes { bytes in
            guard let crop = image.cropping(to: center),
                  let context = CGContext(data: bytes.baseAddress, width: 64, height: 36,
                    bitsPerComponent: 8, bytesPerRow: 64 * 4, space: CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
                throw Failure("thumbnail failed")
            }
            context.interpolationQuality = .high
            context.draw(crop, in: CGRect(x: 0, y: 0, width: 64, height: 36))
        }
    }

    func difference(_ other: Self) -> (stable: Bool, novel: Bool) {
        var total = 0, changed = 0
        for i in stride(from: 0, to: rgb.count, by: 4) {
            let distance = abs(Int(rgb[i]) - Int(other.rgb[i]))
                + abs(Int(rgb[i+1]) - Int(other.rgb[i+1]))
                + abs(Int(rgb[i+2]) - Int(other.rgb[i+2]))
            total += distance
            if distance >= 3 * 32 { changed += 1 }
        }
        let mean = Double(total) / (64 * 36 * 3 * 255)
        let localized = Double(changed) >= 0.04 * 64 * 36
        return (mean <= 0.02 && !localized, mean >= 0.06 || localized)
    }
}

struct Event: Codable {
    let event: String
    let seq: Int
    let app: String
    let onset_sec, capture_sec: Double

    var file: String { String(format: "slide-%05d.jpg", seq) }
}

struct Slides {
    let dir: URL
    let limit: Int
    private var history: [Signature] = []
    private var current: Int?
    private var pending: (frame: Signature, onset: Double)?

    init(dir: URL, limit: Int) {
        self.dir = dir
        self.limit = min(200, limit)
    }

    private func append(_ event: Event) throws {
        var line = try JSONEncoder().encode(event)
        line.append(10)
        let log = dir.appendingPathComponent("events.jsonl")
        let handle = try FileHandle(forWritingTo: log)
        defer { try? handle.close() }
        try handle.seekToEnd()
        try handle.write(contentsOf: line)
    }

    mutating func interrupt(at time: Double) throws {
        if current != nil {
            try append(Event(event: "end", seq: 0, app: "", onset_sec: time, capture_sec: time))
        }
        pending = nil
        current = nil
    }

    mutating func observe(_ frame: Signature, app: String, at time: Double) throws -> Event? {
        if let current, !frame.difference(history[current]).novel {
            pending = nil
            return nil
        }
        guard let previous = pending, frame.difference(previous.frame).stable else {
            pending = (frame, time)
            return nil
        }
        pending = nil
        if let index = history.lastIndex(where: { frame.difference($0).stable }) {
            try append(Event(event: "revisit", seq: index + 1, app: app,
                             onset_sec: previous.onset, capture_sec: time))
            current = index
            return nil
        }
        guard history.count < limit else {
            try interrupt(at: previous.onset)
            return nil
        }
        return Event(event: "saved", seq: history.count + 1, app: app,
                     onset_sec: previous.onset, capture_sec: time)
    }

    mutating func save(_ image: CGImage, matching low: Signature, event: Event) throws {
        guard try Signature(image).difference(low).stable else { return }
        let file = dir.appendingPathComponent(event.file)
        let tmp = dir.appendingPathComponent(".\(event.file).tmp")
        defer { try? FileManager.default.removeItem(at: tmp) }
        guard let dest = CGImageDestinationCreateWithURL(tmp as CFURL, "public.jpeg" as CFString, 1, nil)
        else { throw Failure("JPEG destination failed") }
        CGImageDestinationAddImage(dest, image, [kCGImageDestinationLossyCompressionQuality: 0.80] as CFDictionary)
        guard CGImageDestinationFinalize(dest), rename(tmp.path, file.path) == 0
        else { throw Failure("JPEG write failed") }
        try append(event)
        current = history.count
        history.append(low)
        if history.count == limit {
            try append(Event(event: "limit", seq: limit, app: event.app,
                             onset_sec: event.capture_sec, capture_sec: event.capture_sec))
        }
    }
}

func monitor(_ recordPid: pid_t) -> DispatchSourceProcess {
    let source = DispatchSource.makeProcessSource(identifier: recordPid, eventMask: .exit, queue: .global())
    source.setEventHandler { exit(0) }
    source.activate()
    return source
}

func watch(dir: URL, recordPid: pid_t, start: Double, interval: Int, limit: Int) async throws {
    let source = monitor(recordPid)
    defer { source.cancel() }
    guard kill(recordPid, 0) == 0 else { return }
    await MainActor.run {
        _ = NSApplication.shared.setActivationPolicy(.prohibited)
    }
    guard CGPreflightScreenCaptureAccess() else { throw Failure("起動元アプリに画面収録の許可が必要です") }
    try Data().write(to: dir.appendingPathComponent("events.jsonl"), options: .withoutOverwriting)
    var slides = Slides(dir: dir, limit: limit)
    let clock = ContinuousClock()
    var deadline = clock.now
    var target: Target?
    while kill(recordPid, 0) == 0 {
        let time = max(0, Date().timeIntervalSince1970 - start)
        let thermal = ProcessInfo.processInfo.thermalState
        if thermal == .serious || thermal == .critical {
            try slides.interrupt(at: time)
        } else {
            let space = try FileManager.default.attributesOfFileSystem(forPath: dir.path)
            guard let free = space[.systemFreeSize] as? NSNumber, free.int64Value >= 512 * 1024 * 1024
            else { throw Failure("画面保存に必要な空き容量がありません") }
            if target == nil { target = try? await Target.select() }
            if try await target?.poll(&slides, at: time) != true {
                target = nil
                try slides.interrupt(at: time)
            }
        }
        let step = Duration.seconds(target == nil ? 5 : interval)
        repeat { deadline += step } while deadline <= clock.now
        try await clock.sleep(until: deadline)
    }
}

extension Signature {
    var layout: (flat: Double, edge: Double, dark: Double) {
        var colors = [Int: Int]()
        var edges = 0
        var dark = 0
        for i in stride(from: 0, to: rgb.count, by: 4) {
            let r = Int(rgb[i]), g = Int(rgb[i + 1]), b = Int(rgb[i + 2])
            let key = (r >> 4) * 256 + (g >> 4) * 16 + (b >> 4)
            colors[key, default: 0] += 1
            if max(r, g, b) < 55 && (max(r, g, b) - min(r, g, b)) < 16 { dark += 1 }
            func edge(_ j: Int) -> Bool {
                (0..<3).contains { abs(Int(rgb[i+$0]) - Int(rgb[j+$0])) >= 40 }
            }
            if i % 256 != 0 && edge(i - 4) { edges += 1 }
            if i >= 256 && edge(i - 256) { edges += 1 }
        }
        return (Double(colors.values.max() ?? 0) / (64 * 36), Double(edges) / (63 * 36 + 64 * 35),
                Double(dark) / (64 * 36))
    }
}

struct Appearance: Encodable {
    let onset_sec, end_sec: Double
    let onset_time, end_time: String

    init(_ onset: Double, _ end: Double) {
        func label(_ sec: Double) -> String { String(format: "%02d:%02d", Int(sec) / 60, Int(sec) % 60) }
        onset_sec = onset
        end_sec = max(onset, end)
        onset_time = label(onset_sec)
        end_time = label(end_sec)
    }
}

struct Block {
    let text: String
    let box: CGRect
}

struct Frame: Encodable {
    let seq: Int
    let file, app, kind: String
    let read_image_recommended, adopted: Bool
    let appearances: [Appearance]
    let title_guess, text: String
    let char_count: Int
    let has_table_hint: Bool
    let flat_bg_ratio, edge_density: Double

    init(_ event: Event, appearances: [Appearance], blocks: [Block],
         layout: (flat: Double, edge: Double, dark: Double), faces: Int = 0) {
        seq = event.seq
        file = event.file
        app = event.app
        self.appearances = appearances
        flat_bg_ratio = layout.flat
        edge_density = layout.edge
        let allText = blocks.map(\.text).joined(separator: " ").lowercased()
        let sharing = ["共有中", "画面共有中", "presenting", "sharing"].contains { allText.contains($0) }
        let idleUI = !sharing && [
            "ギャラリー", "ロビー", "待機中", "待機室", "他の参加者を待っています", "他のユーザーを待っています",
            "waiting for others", "no one is sharing", "you're the only one",
        ].contains { allText.contains($0) }
        let body = blocks.filter { (0.06..<0.94).contains($0.box.midY) }.sorted {
            $0.box.midY == $1.box.midY ? $0.box.minX < $1.box.minX : $0.box.midY > $1.box.midY
        }
        text = body.map(\.text).joined(separator: "\n")
        title_guess = body.first?.text ?? ""
        char_count = body.reduce(0) { $0 + $1.text.count }
        let cells = body.filter { $0.text.count <= 16 }
        let numeric = cells.filter {
            $0.text.contains { ("0"..."9").contains($0) || ("０"..."９").contains($0) || "%％件".contains($0) }
        }
        let rows = Dictionary(grouping: cells) { Int(($0.box.midY * 40).rounded()) }
        let columns = Dictionary(grouping: cells) { Int(($0.box.minX * 30).rounded()) }
        has_table_hint = numeric.count >= 4 && numeric.count * 2 >= body.count ||
            rows.values.filter { $0.count >= 2 }.count >= 2 && columns.values.filter { $0.count >= 2 }.count >= 2
        let maxLine = body.map(\.text.count).max() ?? 0
        let darkRoster = layout.dark >= 0.55 && !has_table_hint && char_count < 60 && maxLine <= 16 && layout.edge < 0.04
        let staticCamera = faces >= 1 && !has_table_hint && char_count < 60
        if idleUI || staticCamera || darkRoster {
            kind = "camera_or_ui"
        } else if has_table_hint {
            kind = "table"
        } else if char_count >= 40 || body.count >= 4 {
            kind = "text"
        } else if (layout.flat >= 0.35 && (char_count >= 6 || layout.edge >= 0.04)) ||
                    (layout.edge >= 0.08 && char_count >= 6) {
            kind = "visual"
        } else {
            kind = "camera_or_ui"
        }
        adopted = kind != "camera_or_ui"
        read_image_recommended = kind == "visual" || kind == "table"
    }
}

struct Index: Encodable {
    let schema_version = 1
    let session_id: String
    let frames: [Frame]
}

func recognize(_ url: URL, event: Event, appearances: [Appearance]) throws -> Frame {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { throw Failure("invalid JPEG") }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["ja-JP", "en-US"]
    let faceRequest = VNDetectFaceRectanglesRequest()
    try VNImageRequestHandler(cgImage: image).perform([request, faceRequest])
    let blocks = (request.results ?? []).compactMap { observation -> Block? in
        guard let top = observation.topCandidates(1).first, top.confidence >= 0.5 else { return nil }
        return Block(text: top.string, box: observation.boundingBox)
    }
    return try Frame(event, appearances: appearances, blocks: blocks,
                     layout: Signature(image).layout, faces: (faceRequest.results ?? []).count)
}

func checkIdle(_ state: URL) throws {
    struct State: Decodable { let record_pid: pid_t }
    guard FileManager.default.fileExists(atPath: state.path) else { return }
    let pid = try JSONDecoder().decode(State.self, from: Data(contentsOf: state)).record_pid
    if pid > 0 && kill(pid, 0) == 0 { throw Failure("録音中のため画面の文字認識を延期します") }
}

func ocr(dir: URL, duration: Double, readFrame: (URL, Event, [Appearance]) throws -> Frame = recognize) throws {
    let session = dir.deletingLastPathComponent()
    let state = session.deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("state.json")
    try checkIdle(state)
    let lines = try Data(contentsOf: dir.appendingPathComponent("events.jsonl")).split(separator: 10)
    let events = try lines.map { try JSONDecoder().decode(Event.self, from: $0) }.filter { $0.event != "limit" }
    var appearances: [Int: [Appearance]] = [:]
    for (i, event) in events.enumerated() where event.event != "end" {
        let end = i+1 < events.count ? events[i+1].onset_sec : max(duration, event.capture_sec)
        appearances[event.seq, default: []].append(Appearance(event.onset_sec, end))
    }
    var frames: [Frame] = []
    for event in events where event.event == "saved" {
        try checkIdle(state)
        try autoreleasepool {
            frames.append(try readFrame(dir.appendingPathComponent(event.file), event, appearances[event.seq] ?? []))
        }
    }
    guard !frames.isEmpty else { throw Failure("保存済みの画面イベントがありません") }
    let data = try JSONEncoder().encode(Index(session_id: session.lastPathComponent, frames: frames))
    try checkIdle(state)
    try data.write(to: dir.appendingPathComponent("ocr.json"), options: .atomic)
}

#if !SCREEN_TEST
@main
enum CLI {
    static func main() async {
        let args = Array(CommandLine.arguments.dropFirst())
        do {
            func option(_ name: String) throws -> String {
                guard let i = args.firstIndex(of: name), i+1 < args.count else { throw Failure(name) }
                return args[i+1]
            }
            let dir = URL(fileURLWithPath: try option("--dir"), isDirectory: true)
            switch args.first {
            case "watch":
                guard let pid = try pid_t(option("--record-pid")), pid > 0,
                      let start = try Double(option("--start")), start.isFinite,
                      let interval = try Int(option("--interval")), (1...86400).contains(interval),
                      let limit = try Int(option("--max-frames")), limit > 0 else { throw Failure("watch options") }
                try await watch(dir: dir, recordPid: pid, start: start, interval: interval, limit: limit)
            case "ocr":
                guard let duration = try Double(option("--duration")), duration.isFinite, duration >= 0
                else { throw Failure("ocr duration") }
                try ocr(dir: dir, duration: duration)
            default:
                throw Failure("watch | ocr")
            }
        } catch {
            FileHandle.standardError.write(Data("\(error)\n".utf8))
            exit(1)
        }
    }
}
#endif
