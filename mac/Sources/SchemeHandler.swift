import Cocoa
import WebKit

/// Beantwortet alle Anfragen der Oberfläche (fundstueck://app/...) direkt in Swift.
final class SchemeHandler: NSObject, WKURLSchemeHandler {
    weak var webView: WKWebView?
    weak var window: NSWindow?

    private var stopped = Set<ObjectIdentifier>()   // nur auf dem Main-Thread benutzen
    private let lock = NSLock()
    private var cancelFlags = [ObjectIdentifier: CancelFlag]()
    private let work = DispatchQueue(label: "fundstueck.search", qos: .userInitiated, attributes: .concurrent)

    final class CancelFlag {
        private let l = NSLock()
        private var v = false
        var isSet: Bool { l.lock(); defer { l.unlock() }; return v }
        func set() { l.lock(); v = true; l.unlock() }
    }

    // MARK: WKURLSchemeHandler

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        guard let url = task.request.url else { return }
        let path = url.path.isEmpty ? "/" : url.path
        let qs = SchemeHandler.query(url)
        switch path {
        case "/", "/index.html":
            sendResource(task, "index", "html", "text/html; charset=utf-8")
        case "/icon.svg":
            sendResource(task, "icon", "svg", "image/svg+xml")
        case "/manifest.json":
            sendResource(task, "manifest", "json", "application/manifest+json")
        case "/api/info":
            sendJSON(task, info())
        case "/api/volumes":
            sendJSON(task, ["volumes": Search.volumes()])
        case "/api/open":
            open(task, qs)
        case "/api/choose":
            choose(task)
        case "/api/search":
            search(task, qs)
        case "/api/file":
            sendFile(task, qs)
        default:
            sendJSON(task, ["error": "Unbekannt"], status: 404)
        }
    }

    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {
        let id = ObjectIdentifier(task)
        stopped.insert(id)
        lock.lock()
        cancelFlags[id]?.set()
        lock.unlock()
    }

    // MARK: Antworten (alles auf dem Main-Thread)

    private func respond(_ task: WKURLSchemeTask, status: Int, type: String) {
        let res = HTTPURLResponse(url: task.request.url!, statusCode: status, httpVersion: "HTTP/1.1",
                                  headerFields: ["Content-Type": type, "Cache-Control": "no-store"])!
        task.didReceive(res)
    }

    private func finish(_ task: WKURLSchemeTask) {
        let id = ObjectIdentifier(task)
        if !stopped.contains(id) { task.didFinish() }
        stopped.remove(id)
    }

    private func sendData(_ task: WKURLSchemeTask, _ data: Data, type: String, status: Int = 200) {
        let id = ObjectIdentifier(task)
        if stopped.contains(id) { stopped.remove(id); return }
        respond(task, status: status, type: type)
        task.didReceive(data)
        task.didFinish()
    }

    private func sendJSON(_ task: WKURLSchemeTask, _ obj: Any, status: Int = 200) {
        let data = (try? JSONSerialization.data(withJSONObject: obj, options: [])) ?? Data("{}".utf8)
        sendData(task, data, type: "application/json; charset=utf-8", status: status)
    }

    private func sendResource(_ task: WKURLSchemeTask, _ name: String, _ ext: String, _ type: String) {
        if let u = Bundle.main.url(forResource: name, withExtension: ext), let d = try? Data(contentsOf: u) {
            sendData(task, d, type: type)
        } else {
            sendData(task, Data("Nicht gefunden".utf8), type: "text/plain", status: 404)
        }
    }

    // MARK: API

    private func info() -> [String: Any] {
        return [
            "device": Host.current().localizedName ?? "Mac",
            "platform": "mac",
            "local": true,
            "home": NSHomeDirectory(),
            "url": "",
            "pin": NSNull(),
            "canOpen": true,
            "canChoose": true,
            "canReveal": true,
            "canQuit": false,
            "app": true,
            "spotlight": false,
            "version": Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "1.0",
        ]
    }

    private func open(_ task: WKURLSchemeTask, _ qs: [String: [String]]) {
        let p = qs["p"]?.first ?? ""
        let how = qs["how"]?.first ?? "open"
        guard FileManager.default.fileExists(atPath: p) else {
            sendJSON(task, ["error": "Nicht gefunden"], status: 404); return
        }
        let url = URL(fileURLWithPath: p)
        switch how {
        case "reveal":
            NSWorkspace.shared.activateFileViewerSelecting([url])
        case "share":
            if let view = webView {
                let picker = NSSharingServicePicker(items: [url])
                let r = NSRect(x: view.bounds.midX - 1, y: view.bounds.midY - 1, width: 2, height: 2)
                picker.show(relativeTo: r, of: view, preferredEdge: .minY)
            }
        default:
            NSWorkspace.shared.open(url)
        }
        sendJSON(task, ["ok": true])
    }

    private func choose(_ task: WKURLSchemeTask) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = "Wählen"
        panel.message = "Ordner für die Suche wählen"
        let done: (NSApplication.ModalResponse) -> Void = { [weak self] resp in
            guard let self = self else { return }
            if resp == .OK, let u = panel.url {
                self.sendJSON(task, ["path": u.path])
            } else {
                self.sendJSON(task, ["cancel": true])
            }
        }
        if let w = window { panel.beginSheetModal(for: w, completionHandler: done) }
        else { done(panel.runModal()) }
    }

    private func sendFile(_ task: WKURLSchemeTask, _ qs: [String: [String]]) {
        let p = qs["p"]?.first ?? ""
        guard let d = FileManager.default.contents(atPath: p) else {
            sendJSON(task, ["error": "Datei nicht gefunden"], status: 404); return
        }
        sendData(task, d, type: "application/octet-stream")
    }

    private func search(_ task: WKURLSchemeTask, _ qs: [String: [String]]) {
        let opts: Search.Options
        do {
            opts = try Search.Options(qs)
        } catch let e as Search.OptionError {
            sendJSON(task, ["error": e.message], status: 400); return
        } catch {
            sendJSON(task, ["error": "Fehler"], status: 400); return
        }
        respond(task, status: 200, type: "application/x-ndjson; charset=utf-8")
        let id = ObjectIdentifier(task)
        let flag = CancelFlag()
        lock.lock(); cancelFlags[id] = flag; lock.unlock()

        work.async { [weak self] in
            Search.run(opts, cancelled: { flag.isSet }) { line in
                let data = Data((line + "\n").utf8)
                DispatchQueue.main.async {
                    guard let self = self, !self.stopped.contains(id) else { return }
                    task.didReceive(data)
                }
            }
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.lock.lock(); self.cancelFlags[id] = nil; self.lock.unlock()
                self.finish(task)
            }
        }
    }

    // MARK: Hilfen

    static func query(_ url: URL) -> [String: [String]] {
        var out = [String: [String]]()
        // URLSearchParams schreibt Leerzeichen als "+" – vor dem Dekodieren zurückwandeln
        guard let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.percentEncodedQueryItems else { return out }
        func dec(_ s: String) -> String {
            let t = s.replacingOccurrences(of: "+", with: " ")
            return t.removingPercentEncoding ?? t
        }
        for it in items {
            out[dec(it.name), default: []].append(dec(it.value ?? ""))
        }
        return out
    }
}
