import CoreGraphics
import CoreText
import Foundation

private func check(_ condition: Bool, _ message: String) throws {
    if !condition { throw Failure(message) }
}

private func testWindows() throws {
    let json = """
    [
      {"id":1,"bundle":"com.microsoft.teams","title":"Chat | Meeting notes | Microsoft Teams","width":1800,"height":1000},
      {"id":2,"bundle":"com.microsoft.teams","title":"Call with Demo","width":900,"height":600},
      {"id":3,"bundle":"com.microsoft.teams2","title":"チャット | 会議 | Microsoft Teams","width":1800,"height":1000},
      {"id":4,"bundle":"com.microsoft.teams2","title":"週次会議 | Microsoft Teams","width":1280,"height":720},
      {"id":5,"bundle":"com.google.Chrome","title":"Teams Meeting - Google Chrome","width":800,"height":600},
      {"id":6,"bundle":"com.microsoft.edgemac","title":"Meet - abc-defg-hij - Microsoft Edge","width":900,"height":600},
      {"id":7,"bundle":"com.google.Chrome","title":"Google Meet - Demo","width":800,"height":600},
      {"id":8,"bundle":"com.microsoft.edgemac","title":"会議 | Microsoft Teams - Microsoft Edge","width":800,"height":600},
      {"id":9,"bundle":"com.microsoft.teams2","title":"会議 共有中","width":900,"height":78},
      {"id":10,"bundle":"us.zoom.xos","title":"Zoom Meeting","width":860,"height":480},
      {"id":11,"bundle":"com.google.Chrome","title":"Mail - Google Chrome","width":1600,"height":900},
      {"id":12,"bundle":"com.microsoft.edgemac","title":"Chat | Microsoft Teams - Microsoft Edge","width":1600,"height":900},
      {"id":13,"bundle":"com.microsoft.teams2","title":"Teams | Microsoft Teams","width":1600,"height":900},
      {"id":14,"bundle":"com.google.Chrome","title":"How to use Google Meet - Help","width":1600,"height":900},
      {"id":15,"bundle":"com.microsoft.teams","title":"Calls | Microsoft Teams","width":1600,"height":900},
      {"id":16,"bundle":"com.citrolabs.ego.lite","title":"定例会議 | Microsoft Teams","width":1100,"height":700},
      {"id":17,"bundle":"com.citrolabs.ego.lite","title":"Gmail - 受信トレイ","width":1100,"height":700},
      {"id":18,"bundle":"com.citrolabs.ego.lite","title":"定例会議 | Microsoft Teams","width":479,"height":270},
      {"id":19,"bundle":"com.citrolabs.ego.lite","title":"定例会議 | Microsoft Teams","width":480,"height":269},
      {"id":20,"bundle":"com.citrolabs.ego.lite","title":"Meet - Demo","width":480,"height":270},
      {"id":21,"bundle":"com.microsoft.teams2","title":"Demo | Acme | user@acme.example","width":1280,"height":720},
      {"id":22,"bundle":"com.microsoft.teams2","title":"Calendar | Acme | user@acme.example","width":1600,"height":900},
      {"id":23,"bundle":"com.microsoft.teams2","title":"チャット | Demo | Acme | user@acme.example","width":1600,"height":900},
      {"id":24,"bundle":"com.microsoft.teams2","title":"Microsoft Teams","width":1600,"height":900}
    ]
    """
    let windows = try JSONDecoder().decode([Window].self, from: Data(json.utf8))
    let expected: [String?] = [nil,"teams",nil,"teams","teams","meet","meet","teams",nil,"zoom",nil,nil,nil,nil,nil,
                               "teams",nil,nil,nil,"meet","teams",nil,nil,nil]
    try check(windows.count == expected.count, "fixture count")
    for (w, app) in zip(windows, expected) {
        try check((w.eligible ? w.app : nil) == app, "window \(w.id)")
    }
    let target = windows[19]
    let attrs: [String: Any] = [
        kCGWindowNumber as String: target.id, kCGWindowLayer as String: 0,
        kCGWindowOwnerPID as String: Int32(42), kCGWindowIsOnscreen as String: true,
        kCGWindowName as String: target.title, kCGWindowBounds as String: ["Width": 480, "Height": 270]
    ]
    try check(target.valid(attrs, pid: 42), "valid target")
    for key in attrs.keys {
        var changed = attrs
        changed.removeValue(forKey: key)
        try check(!target.valid(changed, pid: 42), "missing \(key)")
    }
    for (key, value) in [kCGWindowIsOnscreen as String: false, kCGWindowLayer as String: 1,
                         kCGWindowName as String: "Mail", kCGWindowOwnerPID as String: Int32(43),
                         kCGWindowBounds as String: ["Width": 480, "Height": 269]] as [String: Any] {
        var changed = attrs
        changed[key] = value
        try check(!target.valid(changed, pid: 42), "changed \(key)")
    }
}

private func image(_ n: Int, scale: Int = 1, toolbar: Bool = false, label: Bool = false) throws -> CGImage {
    guard let g = CGContext(data: nil, width: 320 * scale, height: 180 * scale, bitsPerComponent: 8,
                            bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
    else { throw Failure("context") }
    g.scaleBy(x: CGFloat(scale), y: CGFloat(scale))
    g.setFillColor(gray: 1, alpha: 1)
    g.fill(CGRect(x: 0, y: 0, width: 320, height: 180))
    g.setFillColor(gray: 0, alpha: 1)
    for i in 0..<8 where n & (1 << i) != 0 {
        g.fill(CGRect(x: 32 + i * 32, y: 20, width: 24, height: 98))
    }
    if toolbar { g.fill(CGRect(x: 0, y: 0, width: 320, height: 12)) }
    if label {
        let font = CTFontCreateWithName("HiraginoSans-W6" as CFString, 24, nil)
        let text = NSAttributedString(string: "日本語の会議資料", attributes: [
            NSAttributedString.Key(kCTFontAttributeName as String): font
        ])
        g.textPosition = CGPoint(x: 44, y: 133)
        CTLineDraw(CTLineCreateWithAttributedString(text), g)
    }
    guard let result = g.makeImage() else { throw Failure("image") }
    return result
}

private func testSlides(_ dir: URL) throws {
    let log = dir.appendingPathComponent("events.jsonl")
    try Data().write(to: log)
    var slides = Slides(dir: dir, limit: 999)
    func feed(_ n: Int, _ time: Double, high: Int? = nil, toolbar: Bool = false) throws -> Bool {
        try autoreleasepool {
            let low = try Signature(image(n, toolbar: toolbar))
            guard let event = try slides.observe(low, app: "meet", at: time) else { return false }
            try slides.save(image(high ?? n, scale: 3), matching: low, event: event)
            return true
        }
    }
    try check(try !feed(0, 0), "premature capture")
    try slides.interrupt(at: 1)
    try check(try !feed(0, 3), "interrupted")
    try check(try feed(0, 6, high: 1), "high resolution request")
    try check(try Data(contentsOf: log).isEmpty, "changed during capture")
    for n in 0..<200 {
        let time = Double(10 + n * 6)
        try check(try !feed(n, time), "first observation \(n)")
        try check(try feed(n, time + 3), "stable \(n)")
    }
    try check(try !feed(199, 1210, toolbar: true), "toolbar")
    try check(try !feed(200, 1213), "limit pending")
    try check(try !feed(200, 1216), "limit")
    try check(try !feed(0, 1219), "revisit pending")
    try check(try !feed(0, 1222), "high resolution revisit")
    let events = try Data(contentsOf: log).split(separator: 10).map { try JSONDecoder().decode(Event.self, from: $0) }
    try check(events.filter { $0.event == "saved" }.count == 200, "frame count")
    try check(events.suffix(3).map(\.event) == ["limit", "end", "revisit"], "limit events")
    try check(events.last?.seq == 1 && events.last?.onset_sec == 1219, "revisit sequence")
    try check(try FileManager.default.contentsOfDirectory(atPath: dir.path).count == 201, "JPEG count")
}

private func testClassification() throws {
    let event = Event(event: "saved", seq: 1, app: "teams", onset_sec: 1, capture_sec: 4)
    func block(_ text: String, _ y: Double, _ x: Double = 0.2) -> Block {
        Block(text: text, box: CGRect(x: x, y: y, width: 0.1, height: 0))
    }
    func frame(_ blocks: [Block], layout: (Double, Double, Double) = (0.8, 0.01, 0.0), faces: Int = 0) -> Frame {
        Frame(event, appearances: [], blocks: blocks, layout: layout, faces: faces)
    }
    let visual = frame([block("上", 0.94), block("下", 0.059), block("資料の見出し", 0.93), block("図", 0.06)])
    try check(visual.text == "資料の見出し\n図" && visual.title_guess == "資料の見出し" && visual.char_count == 7,
              "OCR bounds")
    try check(visual.kind == "visual" && visual.adopted && visual.read_image_recommended, "visual")
    let table = frame([block("列", 0.8), block("値", 0.8, 0.6), block("20件", 0.6), block("30％", 0.6, 0.6)])
    try check(table.kind == "table" && table.has_table_hint && table.adopted && table.read_image_recommended, "table")
    let text = frame([block(String(repeating: "文", count: 40), 0.5)])
    try check(text.kind == "text" && text.adopted && !text.read_image_recommended, "text")
    let ui = frame([block("会議", 0.5)])
    try check(ui.kind == "camera_or_ui" && !ui.adopted && !ui.read_image_recommended, "camera")
    let gallery = frame([block("ギャラリー", 0.96), block("参加者 1", 0.7), block("参加者 2", 0.5),
                         block("参加者 3", 0.3), block("参加者 4", 0.2)])
    try check(gallery.kind == "camera_or_ui" && !gallery.adopted, "gallery idle")
    let facesFrame = frame([block("参加者 A", 0.7), block("参加者 B", 0.5), block("参加者 C", 0.3), block("参加者 D", 0.2)],
                           faces: 2)
    try check(facesFrame.kind == "camera_or_ui" && !facesFrame.adopted, "static camera faces")
    let darkRoster = frame([block("参加者 A", 0.7), block("参加者 B", 0.5), block("参加者 C", 0.3), block("参加者 D", 0.2)],
                           layout: (0.75, 0.02, 0.72))
    try check(darkRoster.kind == "camera_or_ui" && !darkRoster.adopted, "dark avatar roster")
    let darkDiagram = frame([block("共有中", 0.96), block("構成図の全体像", 0.7)],
                            layout: (0.65, 0.09, 0.0))
    try check(darkDiagram.kind == "visual" && darkDiagram.adopted, "dark diagram preserved")
}

private func testOCR(_ dir: URL) throws {
    try Data().write(to: dir.appendingPathComponent("events.jsonl"))
    var slides = Slides(dir: dir, limit: 1)
    let low = try Signature(image(0, label: true))
    _ = try slides.observe(low, app: "zoom", at: 2)
    guard let event = try slides.observe(low, app: "zoom", at: 5) else { throw Failure("OCR event") }
    try slides.save(image(0, scale: 4, label: true), matching: low, event: event)
    try slides.interrupt(at: 10)
    _ = try slides.observe(low, app: "zoom", at: 12)
    _ = try slides.observe(low, app: "zoom", at: 15)
    let state = dir.deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().appendingPathComponent("state.json")
    do {
        try ocr(dir: dir, duration: 65) { _, event, appearances in
            let recording = #"{"session_id":"next","record_pid":\#(getpid())}"#
            try Data(recording.utf8).write(to: state)
            return Frame(event, appearances: appearances, blocks: [], layout: (0, 0, 0))
        }
        throw Failure("published incomplete OCR")
    } catch let error as Failure where error.message.contains("録音中") {}
    try check(!FileManager.default.fileExists(atPath: dir.appendingPathComponent("ocr.json").path), "partial index")
    try FileManager.default.removeItem(at: state)
    try ocr(dir: dir, duration: 65)
    let data = try Data(contentsOf: dir.appendingPathComponent("ocr.json"))
    guard let index = try JSONSerialization.jsonObject(with: data) as? [String: Any],
          index["schema_version"] as? Int == 1, index["session_id"] as? String == "demo",
          let frames = index["frames"] as? [[String: Any]], frames.count == 1, let frame = frames.first,
          let appearances = frame["appearances"] as? [[String: Any]], appearances.count == 2
    else { throw Failure("index") }
    try check(Set(frame.keys) == ["seq", "file", "app", "kind", "read_image_recommended", "adopted",
              "appearances", "title_guess", "text", "char_count", "has_table_hint", "flat_bg_ratio", "edge_density"],
              "schema")
    try check((frame["text"] as? String)?.contains("日本語") == true, "Vision")
    try check(appearances[0]["onset_sec"] as? Double == 2 && appearances[0]["end_sec"] as? Double == 10 &&
              appearances[1]["onset_time"] as? String == "00:12" && appearances[1]["end_time"] as? String == "01:05",
              "appearances")
}

@main
enum ScreenTests {
    static func main() {
        do {
            if CommandLine.arguments[1] == "monitor", let pid = pid_t(CommandLine.arguments[2]) {
                let source = monitor(pid)
                defer { source.cancel() }
                FileHandle.standardOutput.write(Data("ready\n".utf8))
                sleep(5)
                throw Failure("record process exit was missed")
            }
            let root = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
            let dir = root.appendingPathComponent("sessions/demo/screens")
            let slides = root.appendingPathComponent("slides")
            for path in [dir, slides] {
                try FileManager.default.createDirectory(at: path, withIntermediateDirectories: true)
            }
            try testWindows()
            try testClassification()
            try testSlides(slides)
            try testOCR(dir)
            print("OK")
        } catch {
            print("NG（\(error)）")
            exit(1)
        }
    }
}
