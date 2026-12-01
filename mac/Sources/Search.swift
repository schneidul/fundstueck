import Foundation

/// Die eigentliche Dateisuche (gleiche Regeln wie die Python- und Android-Version).
enum Search {
    static let home = NSHomeDirectory()

    static let skipDirs: Set<String> = [
        "/System/Volumes", "/dev", "/private/var/vm", "/net", "/home", "/.vol",
        "/.Spotlight-V100", "/.fseventsd", "/.DocumentRevisions-V100",
    ]
    static let systemDirs: Set<String> = [
        "/System", "/Library", "/private", "/usr", "/bin", "/sbin", "/cores", "/opt",
        "/etc", "/var", "/tmp", home + "/Library",
    ]
    static let systemNames: Set<String> = [
        "Backups.backupdb", ".Trashes", ".Spotlight-V100", ".fseventsd", "$RECYCLE.BIN",
        "System Volume Information", "LOST.DIR",
    ]
    static let packageExt: Set<String> = [
        "app", "bundle", "framework", "photoslibrary", "musiclibrary", "tvlibrary", "imovielibrary",
        "fcpbundle", "plugin", "kext", "xcarchive", "xcodeproj", "playground", "rtfd", "pages",
        "numbers", "key", "band", "logicx", "pkg", "mpkg", "photolibrary", "aplibrary",
        "migratedphotolibrary", "appex",
    ]
    static let kinds: [String: Set<String>] = [
        "bild": set("jpg jpeg png gif heic heif webp tif tiff bmp svg raw cr2 cr3 nef arw dng psd ico avif"),
        "video": set("mp4 mov m4v avi mkv wmv webm mpg mpeg 3gp mts"),
        "audio": set("mp3 m4a aac wav aif aiff flac ogg opus wma caf mid midi amr"),
        "dokument": set("pdf doc docx pages txt rtf rtfd odt md xls xlsx numbers csv ods ppt pptx key odp epub"),
        "archiv": set("zip rar 7z tar gz tgz bz2 xz dmg iso pkg apk"),
        "programm": set("app exe command sh py apk"),
    ]
    static func set(_ s: String) -> Set<String> { Set(s.split(separator: " ").map(String.init)) }

    static func ext(_ name: String) -> String {
        guard let i = name.lastIndex(of: "."), i != name.startIndex else { return "" }
        return String(name[name.index(after: i)...]).lowercased()
    }

    // MARK: Laufwerke

    static func volumes() -> [[String: Any]] {
        var out = [[String: Any]]()
        let keys: [URLResourceKey] = [.volumeNameKey, .volumeTotalCapacityKey, .volumeAvailableCapacityKey,
                                      .volumeIsInternalKey, .volumeIsRootFileSystemKey,
                                      .volumeAvailableCapacityForImportantUsageKey]
        let urls = FileManager.default.mountedVolumeURLs(includingResourceValuesForKeys: keys,
                                                          options: [.skipHiddenVolumes]) ?? []
        for u in urls {
            let v = try? u.resourceValues(forKeys: Set(keys))
            let path = u.path
            if path.hasPrefix("/System/Volumes") { continue }
            if path.hasPrefix("/Volumes/com.apple.TimeMachine") { continue }
            let isRoot = v?.volumeIsRootFileSystem ?? (path == "/")
            var name = v?.volumeName ?? (path as NSString).lastPathComponent
            if isRoot { name += " (intern)" }
            var free: Any = NSNull()
            if let f = v?.volumeAvailableCapacityForImportantUsage, f > 0 { free = f }
            else if let f = v?.volumeAvailableCapacity { free = f }
            var total: Any = NSNull()
            if let t = v?.volumeTotalCapacity { total = t }
            out.append([
                "path": path,
                "name": name.precomposedStringWithCanonicalMapping,
                "internal": isRoot,
                "total": total,
                "free": free,
            ])
        }
        return out
    }

    // MARK: Optionen

    struct OptionError: Error { let message: String }

    struct Options {
        var roots: [String] = []
        var match: (String) -> Bool = { _ in true }
        var kind = "alles"
        var hidden = false, system = false, packages = false
        var limit = 5000
        var minB: Double = 0, maxB: Double = 0
        var cutoff: Date? = nil

        init(_ qs: [String: [String]]) throws {
            func g(_ k: String, _ d: String = "") -> String { qs[k]?.first ?? d }
            let q = g("q").trimmingCharacters(in: .whitespaces)
            let mode = g("mode", "contains")
            let cs = g("case") == "1"
            hidden = g("hidden") == "1"
            system = g("system") == "1"
            packages = g("packages") == "1"
            kind = g("kind", "alles")
            limit = max(1, min(Int(g("limit", "5000")) ?? 5000, 50000))
            minB = (Double(g("min")) ?? 0) * 1_048_576
            maxB = (Double(g("max")) ?? 0) * 1_048_576
            if let d = Double(g("days")), d > 0 { cutoff = Date(timeIntervalSinceNow: -d * 86400) }

            let scope = g("scope", "home")
            switch scope {
            case "drives":
                var sorted = Array(Set((qs["vol"] ?? []).filter { Search.isDir($0) })).sorted { $0.count < $1.count }
                var r = [String]()
                for v in sorted where !r.contains(where: { v == $0 || v.hasPrefix($0 == "/" ? "/" : $0 + "/") }) { r.append(v) }
                sorted = r
                roots = sorted
                if roots.isEmpty { throw OptionError(message: "Bitte mindestens ein Laufwerk auswählen.") }
            case "custom":
                let p = (g("path") as NSString).expandingTildeInPath
                if !Search.isDir(p) { throw OptionError(message: "Diesen Ordner gibt es nicht.") }
                roots = [p]
            case "all":
                roots = ["/"]
            default:
                roots = [Search.home]
            }

            if q.isEmpty && kind == "alles" && minB == 0 && maxB == 0 && cutoff == nil {
                throw OptionError(message: "Bitte einen Suchbegriff oder Filter eingeben.")
            }
            if !q.isEmpty { match = try Search.matcher(q, mode: mode, caseSensitive: cs) }
        }
    }

    static func isDir(_ p: String) -> Bool {
        var d: ObjCBool = false
        return FileManager.default.fileExists(atPath: p, isDirectory: &d) && d.boolValue
    }

    static func matcher(_ q0: String, mode: String, caseSensitive cs: Bool) throws -> (String) -> Bool {
        let q = q0.precomposedStringWithCanonicalMapping
        let opts: NSRegularExpression.Options = cs ? [] : [.caseInsensitive]
        if mode == "regex" || mode == "wildcard" {
            var pattern = q
            if mode == "wildcard" {
                var g = q
                if !g.contains("*") && !g.contains("?") { g = "*" + g + "*" }
                pattern = "^" + g.map { c -> String in
                    if c == "*" { return ".*" }
                    if c == "?" { return "." }
                    return NSRegularExpression.escapedPattern(for: String(c))
                }.joined() + "$"
            }
            let rx: NSRegularExpression
            do { rx = try NSRegularExpression(pattern: pattern, options: opts.union(.dotMatchesLineSeparators)) }
            catch { throw OptionError(message: "Ungültiger regulärer Ausdruck.") }
            return { n in rx.firstMatch(in: n, options: [], range: NSRange(n.startIndex..., in: n)) != nil }
        }
        let needle = cs ? q : q.lowercased()
        let words = needle.split(whereSeparator: { $0 == " " }).map(String.init)
        return { n in
            let x = cs ? n : n.lowercased()
            switch mode {
            case "starts": return x.hasPrefix(needle)
            case "ends": return x.hasSuffix(needle)
            case "exact": return x == needle
            default: return words.allSatisfy { x.contains($0) }
            }
        }
    }

    static func kindOK(_ kind: String, _ name: String, isDir: Bool) -> Bool {
        let e = ext(name)
        let pkg = isDir && packageExt.contains(e)
        switch kind {
        case "alles": return true
        case "ordner": return isDir && !pkg
        case "datei": return !isDir || pkg
        default:
            guard let set = kinds[kind] else { return true }
            if kind == "programm" && isDir { return e == "app" }
            if isDir && !pkg { return false }
            return set.contains(e)
        }
    }

    // MARK: Suche

    static func json(_ s: String) -> String {
        var out = "\""
        out.reserveCapacity(s.utf8.count + 2)
        for u in s.unicodeScalars {
            switch u {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            default:
                if u.value < 0x20 || u.value == 0x2028 || u.value == 0x2029 {
                    out += String(format: "\\u%04x", u.value)
                } else {
                    out.unicodeScalars.append(u)
                }
            }
        }
        return out + "\""
    }

    static func run(_ o: Options, cancelled: () -> Bool, emit: (String) -> Void) {
        let t0 = Date()
        var last = Date()
        var batch = [String]()
        var found = 0, seen = 0, dirs = 0
        var limited = false
        var cur = ""
        var queue = o.roots
        var qi = 0

        emit("{\"start\":true,\"engine\":\"walk\",\"roots\":[" + o.roots.map(json).joined(separator: ",") + "]}")

        outer: while qi < queue.count {
            if cancelled() { return }
            let dir = queue[qi]
            qi += 1
            if qi > 50_000 { queue.removeFirst(qi); qi = 0 }
            cur = dir
            dirs += 1
            guard let dp = opendir(dir) else { continue }
            defer { closedir(dp) }
            while let ent = readdir(dp) {
                var nameBuf = ent.pointee.d_name
                let rawName = withUnsafeBytes(of: &nameBuf) { raw -> String in
                    String(cString: raw.bindMemory(to: CChar.self).baseAddress!)
                }
                if rawName == "." || rawName == ".." { continue }
                if !o.hidden && rawName.hasPrefix(".") { continue }
                let full = dir == "/" ? "/" + rawName : dir + "/" + rawName
                let type = ent.pointee.d_type
                var isDir = type == UInt8(DT_DIR)
                if type == UInt8(DT_UNKNOWN) {
                    var st = stat()
                    if lstat(full, &st) == 0 { isDir = (st.st_mode & S_IFMT) == S_IFDIR }
                }
                seen += 1
                let name = rawName.precomposedStringWithCanonicalMapping
                if o.match(name) && kindOK(o.kind, name, isDir: isDir) {
                    var st = stat()
                    let ok0 = lstat(full, &st) == 0
                    let size: Int64? = (isDir || !ok0) ? nil : Int64(st.st_size)
                    let mtime: Double? = ok0 ? Double(st.st_mtimespec.tv_sec) : nil
                    var ok = true
                    if o.minB > 0 || o.maxB > 0 {
                        if let s = size {
                            if o.minB > 0 && Double(s) < o.minB { ok = false }
                            if o.maxB > 0 && Double(s) > o.maxB { ok = false }
                        } else { ok = false }
                    }
                    if ok, let c = o.cutoff {
                        if let m = mtime { if m < c.timeIntervalSince1970 { ok = false } } else { ok = false }
                    }
                    if ok {
                        var item = "{\"p\":" + json(full.precomposedStringWithCanonicalMapping) + ",\"n\":" + json(name)
                        item += ",\"d\":" + (isDir ? "true" : "false")
                        item += ",\"s\":" + (size.map { String($0) } ?? "null")
                        item += ",\"m\":" + (mtime.map { String(Int64($0)) } ?? "null") + "}"
                        batch.append(item)
                        found += 1
                        if found >= o.limit { limited = true; break outer }
                    }
                }
                if isDir {
                    if skipDirs.contains(full) { continue }
                    if !o.system && (systemDirs.contains(full) || systemNames.contains(rawName)) { continue }
                    if !o.packages && packageExt.contains(ext(rawName)) { continue }
                    queue.append(full)
                }
                let now = Date()
                let dt = now.timeIntervalSince(last)
                if (!batch.isEmpty && (dt > 0.2 || batch.count >= 400)) || dt > 0.5 {
                    if cancelled() { return }
                    emit("{\"r\":[" + batch.joined(separator: ",") + "],\"seen\":\(seen),\"dirs\":\(dirs),\"cur\":" + json(cur) + "}")
                    batch.removeAll(keepingCapacity: true)
                    last = now
                }
            }
        }
        let secs = String(format: "%.2f", Date().timeIntervalSince(t0))
        emit("{\"r\":[" + batch.joined(separator: ",") + "],\"seen\":\(seen),\"dirs\":\(dirs),\"done\":true,\"limited\":\(limited),\"secs\":\(secs)}")
    }
}
