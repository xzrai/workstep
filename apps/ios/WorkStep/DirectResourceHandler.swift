import Foundation
import WebKit

// Resource requests return over the existing authenticated JS transport. This is a
// WKURLSchemeHandler, not a network proxy, and never fetches a remote URL itself.
final class DirectResourceHandler: NSObject, WKURLSchemeHandler {
    let host = UUID().uuidString.lowercased()
    var record: ((String, Int) -> Void)?
    var allows: ((WKWebView) -> Bool)?
    private var tasks: [String: WKURLSchemeTask] = [:]
    private var deadlines: [String: DispatchWorkItem] = [:]
    func webView(_ webView: WKWebView, start urlSchemeTask: WKURLSchemeTask) {
        record?("Native resource requested", 0)
        guard allows?(webView) == true, tasks.count < 128, let url = urlSchemeTask.request.url,
              url.host == host, url.scheme == "workstep-resource", url.user == nil, url.password == nil,
              urlSchemeTask.request.httpMethod == "GET", url.path.hasPrefix("/"), !url.path.hasPrefix("//"),
              let data = try? JSONSerialization.data(withJSONObject: [url.path + (url.query.map { "?" + $0 } ?? "")]),
              let pathJSON = String(data: data, encoding: .utf8) else {
            record?("Native resource rejected", 0)
            urlSchemeTask.didFailWithError(URLError(.noPermissionsToReadFile)); return
        }
        let id = UUID().uuidString
        tasks[id] = urlSchemeTask
        let deadline = DispatchWorkItem { [weak self] in self?.fail(id, error: URLError(.timedOut)) }
        deadlines[id] = deadline
        DispatchQueue.main.asyncAfter(deadline: .now() + 60, execute: deadline)
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('workstep:direct-native-resource',{detail:{id:'\(id)',path:\(pathJSON)[0]}}))") { [weak self] _, error in
            if let error { self?.fail(id, error: error) }
        }
    }
    func webView(_ webView: WKWebView, stop urlSchemeTask: WKURLSchemeTask) {
        guard let id = tasks.first(where: { $0.value === urlSchemeTask })?.key else { return }
        tasks.removeValue(forKey: id); deadlines.removeValue(forKey: id)?.cancel()
    }
    func receive(_ object: [String: Any], origin: String) {
        guard let id = object["id"] as? String, let task = tasks[id], let url = task.request.url,
              let status = object["status"] as? Int, (200...599).contains(status),
              let body = object["body"] as? String, body.utf8.count <= 90 * 1024 * 1024,
              let bytes = Data(base64Encoded: body), bytes.count <= 64 * 1024 * 1024 else { return }
        tasks.removeValue(forKey: id); deadlines.removeValue(forKey: id)?.cancel()
        let contentType = (object["contentType"] as? String).flatMap { $0.count < 256 && !$0.contains("\r") && !$0.contains("\n") ? $0 : nil } ?? "application/octet-stream"
        guard let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: [
            "Content-Type": contentType, "Content-Length": String(bytes.count), "Access-Control-Allow-Origin": origin,
            "Cache-Control": "no-store", "Access-Control-Allow-Methods": "GET", "Cross-Origin-Resource-Policy": "cross-origin",
        ]) else { task.didFailWithError(URLError(.badServerResponse)); return }
        record?("Native resource response", status)
        task.didReceive(response); task.didReceive(bytes); task.didFinish()
    }
    func cancel() { for id in Array(tasks.keys) { fail(id, error: URLError(.cancelled)) } }
    private func fail(_ id: String, error: Error) {
        record?("Native resource failed", (error as NSError).code)
        deadlines.removeValue(forKey: id)?.cancel(); tasks.removeValue(forKey: id)?.didFailWithError(error)
    }
}
