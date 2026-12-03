import UIKit
import WebKit
import AVFoundation

final class BrowserViewController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    private let defaults = UserDefaults.standard
    private let diagnostics = Diagnostics()
    lazy var notifications = CompletionNotifications(diagnostics: diagnostics)
    private let downloads = DownloadCoordinator()
    private let systemSpeech = SystemSpeech()
    private let nativeDirect = NativeDirectBridge()
    private let directResources = DirectResourceHandler()
    private var mediaGeneration = 0
    private var requestingMedia = false
    private var server: ServerAddress?
    private var activeP2p: P2pConnection?
    private var policy: NavigationPolicy?
    private var webView: WKWebView?
    private var urlObservation: NSKeyValueObservation?
    private var navigationDeadline: DispatchWorkItem?
    private var renderCheck: DispatchWorkItem?
    private var softReloadFallback: DispatchWorkItem?
    private var softReloadGeneration = 0
    private var p2pBackgroundTask: UIBackgroundTaskIdentifier = .invalid
    private var backgroundAt: Date?
    private var openingNotification = false
    private var pendingNotification: URL?
    private var recoveredCrash = false
    private var checkingPage = false
    private var loadingBundledTest = false
    private let floating = UIButton(type: .system)
    private var floatX: NSLayoutConstraint!
    private var floatY: NSLayoutConstraint!
    private let statusPanel = UIStackView()
    private let statusLabel = UILabel()
    private let spinner = UIActivityIndicatorView(style: .medium)
    private let retry = UIButton(type: .system)

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        configureStatus(); configureFloatingButton()
        directResources.record = { [weak self] category, code in self?.diagnostics.record(category, code: code) }
        directResources.allows = { [weak self] web in
            guard let self, web === self.webView, let url = web.url else { return false }
            return self.activeP2p?.containsNativePage(url) == true
        }
        nativeDirect.reply = { [weak self] name, raw in
            guard let self, let web = self.webView, let current = web.url, let device = self.activeP2p,
                  device.containsNativePage(current),
                  let data = try? JSONSerialization.data(withJSONObject: [raw]),
                  let json = String(data: data, encoding: .utf8) else { return }
            web.evaluateJavaScript("window.\(name)?.onmessage?.({data: \(json)[0]})")
        }
        downloads.presenter = self
        downloads.onError = { [weak self] in self?.showMessage("Could not save the file. Try again and save one file at a time.") }
        notifications.currentPage = { [weak self] in self?.webView?.url }
        notifications.onOpen = { [weak self] url in self?.openNotification(url) }
        let p2pURL = defaults.string(forKey: "p2p_active_url")
        if let item = P2pStore().load().first(where: { $0.entryURL.absoluteString == p2pURL }) { connect(item.server, p2p: item) }
        else if let raw = defaults.string(forKey: "server"), let server = try? ServerAddress(raw) { connect(server) }
        else { setStatus("连接你的 WorkStep 服务", loading: false) }
    }
    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        if server == nil && presentedViewController == nil { showSetup() }
    }
    override func viewDidLayoutSubviews() { super.viewDidLayoutSubviews(); clampFloatingButton() }

    private func configureStatus() {
        statusPanel.axis = .vertical; statusPanel.spacing = 16; statusPanel.alignment = .fill
        statusPanel.backgroundColor = .systemBackground; statusPanel.isLayoutMarginsRelativeArrangement = true
        statusPanel.layoutMargins = UIEdgeInsets(top: 24, left: 24, bottom: 24, right: 24)
        statusPanel.translatesAutoresizingMaskIntoConstraints = false
        statusLabel.numberOfLines = 0; statusLabel.textAlignment = .center; statusLabel.font = .preferredFont(forTextStyle: .body)
        retry.setTitle("重试", for: .normal); retry.addTarget(self, action: #selector(hardReload), for: .touchUpInside)
        let devices = UIButton(type: .system); devices.setTitle("返回设备列表", for: .normal)
        devices.addTarget(self, action: #selector(openDevices), for: .touchUpInside)
        let logs = UIButton(type: .system); logs.setTitle("查看日志", for: .normal); logs.addTarget(self, action: #selector(showDiagnostics), for: .touchUpInside)
        for item in [spinner, statusLabel, retry, devices, logs] { statusPanel.addArrangedSubview(item) }
        for button in [retry, devices, logs] { button.heightAnchor.constraint(greaterThanOrEqualToConstant: 44).isActive = true }
        view.addSubview(statusPanel)
        NSLayoutConstraint.activate([
            statusPanel.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor),
            statusPanel.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor),
            statusPanel.centerYAnchor.constraint(equalTo: view.safeAreaLayoutGuide.centerYAnchor)
        ])
    }
    private func configureFloatingButton() {
        floating.setImage(UIImage(systemName: "line.3.horizontal"), for: .normal)
        floating.backgroundColor = .secondarySystemBackground; floating.tintColor = .label
        floating.layer.cornerRadius = 24; floating.layer.borderWidth = 0.5; floating.layer.borderColor = UIColor.separator.cgColor
        floating.accessibilityLabel = "导航菜单"; floating.accessibilityHint = "轻点切换导航，长按打开连接设置，可拖动位置"
        floating.accessibilityIdentifier = "navigationFloat"
        floating.addTarget(self, action: #selector(toggleNavigation), for: .touchUpInside)
        floating.addGestureRecognizer(UILongPressGestureRecognizer(target: self, action: #selector(longPress(_:))))
        floating.addGestureRecognizer(UIPanGestureRecognizer(target: self, action: #selector(drag(_:))))
        floating.translatesAutoresizingMaskIntoConstraints = false; view.addSubview(floating)
        floatX = floating.centerXAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor, constant: 32)
        floatY = floating.centerYAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 180)
        NSLayoutConstraint.activate([floatX, floatY, floating.widthAnchor.constraint(equalToConstant: 48), floating.heightAnchor.constraint(equalToConstant: 48)])
        floating.accessibilityCustomActions = [UIAccessibilityCustomAction(name: "连接设置", target: self, selector: #selector(accessibleMenu))]
    }
    private func clampFloatingButton() {
        let size = view.safeAreaLayoutGuide.layoutFrame.size
        guard size.width > 0, size.height > 0 else { return }
        let x = defaults.object(forKey: "floatX") as? Double ?? 0.09
        let y = defaults.object(forKey: "floatY") as? Double ?? 0.35
        floatX.constant = max(32, min(size.width - 32, size.width * x))
        floatY.constant = max(32, min(size.height - 32, size.height * y))
    }
    @objc private func drag(_ gesture: UIPanGestureRecognizer) {
        let size = view.safeAreaLayoutGuide.layoutFrame.size, delta = gesture.translation(in: view)
        guard size.width > 0, size.height > 0 else { return }
        defaults.set(max(32, min(size.width - 32, floatX.constant + delta.x)) / size.width, forKey: "floatX")
        defaults.set(max(32, min(size.height - 32, floatY.constant + delta.y)) / size.height, forKey: "floatY")
        gesture.setTranslation(.zero, in: view); clampFloatingButton()
    }
    @objc private func longPress(_ gesture: UILongPressGestureRecognizer) { if gesture.state == .began { showMenu() } }
    @objc private func accessibleMenu() -> Bool { showMenu(); return true }
    @objc private func toggleNavigation() {
        guard let server, let url = webView?.url, server.contains(url), statusPanel.isHidden else { showMenu(); return }
        guard let path = Bundle.main.url(forResource: "navigation", withExtension: "js"),
              let script = try? String(contentsOf: path) else { showMenu(); return }
        webView?.evaluateJavaScript(script) { [weak self] value, _ in if value as? Bool != true { self?.showMenu() } }
    }
    private func showMenu() {
        guard presentedViewController == nil else { return }
        let menu = UIAlertController(title: "WorkStep", message: "后台即时通知尚未接入；返回前台后恢复消息。", preferredStyle: .actionSheet)
        for (name, action) in [("修改服务地址", { self.showSetup() }), ("重新加载", { self.reload() }),
                               ("清除网页缓存", { self.clearCache() }), ("返回设备列表", { self.openDevices() }),
                               ("查看日志", { self.showDiagnostics() }), ("发送测试通知", { self.notifications.sendTest() })] {
            menu.addAction(UIAlertAction(title: name, style: .default) { _ in action() })
        }
        if activeP2p != nil {
            menu.addAction(UIAlertAction(title: "直连测试", style: .default) { [weak self] _ in self?.openDirectTest() })
        }
        menu.addAction(UIAlertAction(title: "取消", style: .cancel))
        menu.popoverPresentationController?.sourceView = floating; menu.popoverPresentationController?.sourceRect = floating.bounds
        present(menu, animated: true)
    }
    @objc private func showSetup() {
        guard presentedViewController == nil else { return }
        let setup = ServiceSetupViewController(initial: activeP2p == nil ? server?.origin ?? "" : "", activeP2p: activeP2p)
        setup.onConnect = { [weak self] server in self?.connect(server) }
        setup.onP2pConnect = { [weak self] item in self?.connect(item.server, p2p: item) }
        setup.onDeleteActive = { [weak self] in self?.disconnect() }
        present(UINavigationController(rootViewController: setup), animated: true)
    }
    deinit {
        let task = p2pBackgroundTask
        if task != .invalid {
            DispatchQueue.main.async { UIApplication.shared.endBackgroundTask(task) }
        }
    }

    private func beginP2pBackgroundTask() {
        let ready = webView != nil && statusPanel.isHidden && !checkingPage
        guard ClientPolicy.shouldBeginBackgroundTask(isP2p: activeP2p != nil, isPageReady: ready) else { return }
        endP2pBackgroundTask()
        let task = UIApplication.shared.beginBackgroundTask(withName: "workstep-p2p-keepalive") { [weak self] in
            DispatchQueue.main.async { self?.endP2pBackgroundTask() }
        }
        if task != .invalid {
            p2pBackgroundTask = task
            diagnostics.record("短时后台保活已启动")
        }
    }

    private func endP2pBackgroundTask() {
        guard p2pBackgroundTask != .invalid else { return }
        let task = p2pBackgroundTask
        p2pBackgroundTask = .invalid
        UIApplication.shared.endBackgroundTask(task)
    }

    private func cancelSoftReload() {
        softReloadGeneration &+= 1
        softReloadFallback?.cancel()
        softReloadFallback = nil
    }

    private func disconnect() {
        endP2pBackgroundTask()
        cancelSoftReload()
        nativeDirect.cancel()
        directResources.cancel()
        invalidateMedia()
        navigationDeadline?.cancel(); renderCheck?.cancel(); downloads.cancel()
        checkingPage = false
        webView?.navigationDelegate = nil; webView?.uiDelegate = nil
        webView?.stopLoading(); webView?.configuration.userContentController.removeScriptMessageHandler(forName: "workstep")
        webView?.removeFromSuperview(); webView = nil; urlObservation = nil
        pendingNotification = nil; openingNotification = false
        server = nil; policy = nil; notifications.server = nil; downloads.server = nil
        activeP2p = nil
        defaults.removeObject(forKey: "server")
        defaults.removeObject(forKey: "p2p_active_url")
        setStatus("连接你的 WorkStep 服务", loading: false)
    }
    private func connect(_ server: ServerAddress, p2p: P2pConnection? = nil) {
        endP2pBackgroundTask()
        cancelSoftReload()
        nativeDirect.cancel()
        directResources.cancel()
        invalidateMedia()
        navigationDeadline?.cancel(); renderCheck?.cancel(); downloads.cancel()
        checkingPage = false
        webView?.navigationDelegate = nil; webView?.uiDelegate = nil
        webView?.stopLoading(); webView?.configuration.userContentController.removeScriptMessageHandler(forName: "workstep")
        webView?.removeFromSuperview(); urlObservation = nil
        pendingNotification = nil; openingNotification = false
        self.server = server; activeP2p = p2p; policy = NavigationPolicy(server: server)
        notifications.server = p2p == nil ? server : nil; downloads.server = server
        if let p2p {
            defaults.set(p2p.entryURL.absoluteString, forKey: "p2p_active_url")
            defaults.removeObject(forKey: "server")
        } else {
            defaults.removeObject(forKey: "p2p_active_url")
            defaults.set(server.origin, forKey: "server")
            var book = ServerAddressBook(stored: defaults.stringArray(forKey: "servers") ?? [], active: nil)
            _ = try? book.add(server.origin)
            defaults.set(book.origins, forKey: "servers")
        }
        recoveredCrash = false
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default(); configuration.allowsInlineMediaPlayback = true
        configuration.applicationNameForUserAgent = "WorkStep/iOS"
        if p2p != nil { configuration.setURLSchemeHandler(directResources, forURLScheme: "workstep-resource") }
        let controller = configuration.userContentController
        controller.add(WeakScriptHandler(self), name: "workstep")
        if let path = Bundle.main.url(forResource: "bridge", withExtension: "js"), let source = try? String(contentsOf: path),
           let encoded = try? JSONSerialization.data(withJSONObject: [server.origin]), let array = String(data: encoded, encoding: .utf8) {
            let p2pPath = p2p.map { $0.entryURL.path + "/" } ?? ""
            let pathData = try! JSONSerialization.data(withJSONObject: [p2pPath])
            let pathJSON = String(data: pathData, encoding: .utf8)!
            controller.addUserScript(WKUserScript(source: "const __workstepOrigin = \(array)[0]; const __workstepP2pEntry = \(pathJSON)[0]; const __workstepResourceBase = 'workstep-resource://\(directResources.host)/';\n" + source, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        let web = WKWebView(frame: .zero, configuration: configuration)
        web.navigationDelegate = self; web.uiDelegate = self; web.allowsBackForwardNavigationGestures = true
        web.translatesAutoresizingMaskIntoConstraints = false; view.insertSubview(web, at: 0)
        NSLayoutConstraint.activate([
            web.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor), web.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            web.trailingAnchor.constraint(equalTo: view.trailingAnchor), web.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor)
        ])
        webView = web
        urlObservation = web.observe(\.url, options: [.old, .new]) { [weak self] _, change in
            guard let self else { return }
            if change.oldValue != change.newValue { self.invalidateMedia() }
            guard let url = change.newValue ?? nil, server.shouldRemember(url) else { return }
            self.defaults.set(url.absoluteString, forKey: "page:" + server.origin)
        }
        let remembered = defaults.string(forKey: "page:" + server.origin).flatMap(URL.init(string:))
        web.load(URLRequest(url: p2p?.pairingURL ?? remembered.flatMap { server.shouldRemember($0) ? $0 : nil } ?? server.root))
        notifications.requestPermission()
    }
    private func openDirectTest() {
        guard let device = activeP2p else { return }
        var parts = URLComponents(url: device.pairingURL, resolvingAgainstBaseURL: false)!
        parts.query = "native_direct_test=1"
        if let url = parts.url { webView?.load(URLRequest(url: url)) }
    }
    @objc private func reload() {
        guard server != nil else { showSetup(); return }
        guard let web = webView,
              ClientPolicy.shouldTrySoftReload(
                isP2p: activeP2p != nil,
                hasWebView: true,
                isCheckingPage: checkingPage,
                isStatusVisible: !statusPanel.isHidden
              ) else {
            hardReload()
            return
        }
        cancelSoftReload()
        let generation = softReloadGeneration
        let fallback = DispatchWorkItem { [weak self, weak web] in
            guard let self, self.softReloadGeneration == generation, let web, web === self.webView else { return }
            self.softReloadFallback = nil
            self.diagnostics.record("直连页内刷新超时，回退整页重载")
            self.hardReload()
        }
        softReloadFallback = fallback
        DispatchQueue.main.asyncAfter(deadline: .now() + ClientPolicy.softReloadFallbackSeconds, execute: fallback)
        let script = "(()=>{const detail={handled:false};window.dispatchEvent(new CustomEvent('workstep:soft-reload',{detail}));return detail.handled===true})()"
        web.evaluateJavaScript(script) { [weak self, weak web] result, _ in
            guard let self, self.softReloadGeneration == generation, let web, web === self.webView else { return }
            self.softReloadFallback?.cancel()
            self.softReloadFallback = nil
            if result as? Bool == true {
                self.diagnostics.record("直连页内刷新（保留直连通道）")
            } else {
                self.hardReload()
            }
        }
    }
    @objc private func hardReload() {
        cancelSoftReload()
        guard let server else { showSetup(); return }
        recoveredCrash = false
        if let activeP2p { webView?.load(URLRequest(url: activeP2p.pairingURL)) }
        else if webView?.url == nil { webView?.load(URLRequest(url: server.root)) }
        else { webView?.reload() }
    }
    @objc private func openDevices() {
        guard let server else { return }
        policy = NavigationPolicy(server: server)
        webView?.load(URLRequest(url: (activeP2p?.entryURL ?? server.root).appendingPathComponent("devices")))
    }
    private func clearCache() {
        let types: Set<String> = [WKWebsiteDataTypeDiskCache, WKWebsiteDataTypeMemoryCache]
        WKWebsiteDataStore.default().removeData(ofTypes: types, modifiedSince: .distantPast) { [weak self] in self?.hardReload() }
    }
    @objc private func showDiagnostics() {
        let controller = DiagnosticsViewController(diagnostics: diagnostics)
        present(UINavigationController(rootViewController: controller), animated: true)
    }
    private func setStatus(_ message: String, loading: Bool) {
        statusLabel.text = message; statusPanel.isHidden = false; retry.isHidden = loading
        loading ? spinner.startAnimating() : spinner.stopAnimating()
    }
    private func showMessage(_ message: String) {
        guard presentedViewController == nil else { diagnostics.record("文件操作未完成"); return }
        let alert = UIAlertController(title: "WorkStep", message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "知道了", style: .default)); present(alert, animated: true)
    }
    private func invalidateMedia() {
        mediaGeneration &+= 1
        systemSpeech.stop()
        webView?.setCameraCaptureState(.none, completionHandler: nil)
        webView?.setMicrophoneCaptureState(.none, completionHandler: nil)
    }
    func enteredBackground() {
        backgroundAt = Date()
        invalidateMedia()
        beginP2pBackgroundTask()
    }
    func becameActive() {
        endP2pBackgroundTask()
        guard let backgroundAt else { return }
        self.backgroundAt = nil
        if openingNotification { return }
        let p2pReady = activeP2p != nil && statusPanel.isHidden && !checkingPage
        if ClientPolicy.shouldReload(
            backgroundSeconds: Date().timeIntervalSince(backgroundAt),
            openingNotification: false,
            isP2pReady: p2pReady
        ) { hardReload() }
        else { webView?.evaluateJavaScript("window.dispatchEvent(new Event('workstep:resume'))") }
    }
    private func openNotification(_ url: URL) {
        openingNotification = true
        if webView?.isLoading == true { pendingNotification = url; return }
        navigateToNotification(url)
    }
    private func navigateToNotification(_ url: URL) {
        guard let server, server.shouldRemember(url), let web = webView else { openingNotification = false; return }
        guard let data = try? JSONSerialization.data(withJSONObject: [url.absoluteString]), let json = String(data: data, encoding: .utf8) else { openingNotification = false; return }
        if let current = web.url, server.contains(current) {
            let script = "(()=>{const detail={url:\(json)[0],handled:false};window.dispatchEvent(new CustomEvent('workstep:open-notification',{detail}));return detail.handled})()"
            web.evaluateJavaScript(script) { [weak self] result, _ in
                guard let self, self.server == server else { return }
                if result as? Bool == true { self.openingNotification = false }
                else { web.load(URLRequest(url: url)) }
            }
        } else { web.load(URLRequest(url: url)) }
    }
    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        guard webView === self.webView else { return }
        cancelSoftReload()
        invalidateMedia()
        nativeDirect.cancel()
        directResources.cancel()
        checkingPage = true
        if let url = webView.url { policy?.didStart(url) }
        navigationDeadline?.cancel(); renderCheck?.cancel()
        setStatus("正在连接…", loading: true)
        let deadline = DispatchWorkItem { [weak self] in
            self?.checkingPage = false
            self?.renderCheck?.cancel(); self?.setStatus("The page took too long to load. Try again or return to the device list.", loading: false)
            self?.diagnostics.record("Page load timed out")
        }
        navigationDeadline = deadline; DispatchQueue.main.asyncAfter(deadline: .now() + 180, execute: deadline)
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView === self.webView else { return }
        diagnostics.record("页面加载完成")
        if let pendingNotification { self.pendingNotification = nil; navigateToNotification(pendingNotification); return }
        openingNotification = false
        checkRendered(webView)
    }
    private func checkRendered(_ web: WKWebView) {
        guard checkingPage, let url = web.url else { return }
        if server?.contains(url) != true { pageReady(); return }
        web.evaluateJavaScript("!!document.getElementById('root')?.childElementCount") { [weak self, weak web] result, _ in
            guard let self, self.checkingPage, let web, web === self.webView, web.url == url else { return }
            if result as? Bool == true { self.pageReady() }
            else {
                let check = DispatchWorkItem { [weak self, weak web] in if let web { self?.checkRendered(web) } }
                self.renderCheck = check; DispatchQueue.main.asyncAfter(deadline: .now() + 1, execute: check)
            }
        }
    }
    private func pageReady() { checkingPage = false; navigationDeadline?.cancel(); renderCheck?.cancel(); spinner.stopAnimating(); statusPanel.isHidden = true }
    private func failed(_ error: Error) {
        guard (error as NSError).code != NSURLErrorCancelled else { return }
        checkingPage = false; navigationDeadline?.cancel(); renderCheck?.cancel(); openingNotification = false
        diagnostics.record("Page load failed", code: (error as NSError).code)
        setStatus("Could not load the page. Check the network, server address, and certificate, then try again.", loading: false)
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { failed(error) }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { failed(error) }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        nativeDirect.cancel()
        directResources.cancel()
        invalidateMedia()
        diagnostics.record("网页进程退出")
        if !recoveredCrash {
            recoveredCrash = true
            if let activeP2p { webView.load(URLRequest(url: activeP2p.pairingURL)) }
            else { webView.reload() }
        }
        else { setStatus("The web process closed. Reload the page.", loading: false) }
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url, let server else { decisionHandler(.cancel); return }
        if action.targetFrame?.isMainFrame == false { decisionHandler(.allow); return }
        if loadingBundledTest, action.navigationType == .other,
           (url.absoluteString == "about:blank" || (activeP2p?.server.contains(url) == true && url.path == activeP2p?.entryURL.path)) {
            loadingBundledTest = false
            decisionHandler(.allow)
            return
        }
        if let device = activeP2p, device.server.contains(url), url.path == device.entryURL.path,
           ["native_direct_test=1", "native_tcp_test=1"].contains(url.query ?? ""),
           let resource = Bundle.main.url(forResource: "native-direct-test", withExtension: "html"),
           let html = try? String(contentsOf: resource) {
            decisionHandler(.cancel)
            nativeDirect.cancel()
            directResources.cancel()
            loadingBundledTest = true
            webView.loadHTMLString(html, baseURL: url)
            return
        }
        if action.shouldPerformDownload {
            let trusted = server.contains(url) || (url.scheme == "blob" && url.absoluteString.hasPrefix("blob:" + server.origin + "/"))
            decisionHandler(trusted ? .download : .cancel); return
        }
        if let rewritten = policy?.rewrittenReturn(url) { decisionHandler(.cancel); webView.load(URLRequest(url: rewritten)); return }
        if policy?.allows(url) == true { decisionHandler(.allow); return }
        decisionHandler(.cancel)
        if ["http", "https"].contains(url.scheme ?? ""), url.user == nil, url.password == nil,
           action.navigationType == .linkActivated { UIApplication.shared.open(url) }
    }
    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if response.isForMainFrame, let http = response.response as? HTTPURLResponse, http.statusCode >= 400 {
            decisionHandler(.cancel); failed(NSError(domain: "HTTP", code: http.statusCode)); return
        }
        decisionHandler(response.canShowMIMEType ? .allow : .download)
    }
    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { pageReady(); downloads.accept(download) }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { pageReady(); downloads.accept(download) }
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if action.targetFrame == nil, let url = action.request.url, policy?.allows(url) == true { webView.load(action.request) }
        return nil
    }
    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        let kind: String
        switch type {
        case .camera: kind = "camera"
        case .microphone: kind = "microphone"
        case .cameraAndMicrophone: kind = "cameraAndMicrophone"
        @unknown default: decisionHandler(.deny); return
        }
        var parts = URLComponents()
        parts.scheme = origin.protocol; parts.host = origin.host
        if origin.port != 0 { parts.port = origin.port }
        guard webView === self.webView, !requestingMedia, UIApplication.shared.applicationState != .background,
              let server, let current = webView.url, let source = frame.request.url, let requestedOrigin = parts.url,
              MediaCapturePolicy.allows(server: server, page: current, frame: source, origin: requestedOrigin,
                                        mainFrame: frame.isMainFrame, kind: kind) else { decisionHandler(.deny); return }
        let generation = mediaGeneration
        requestingMedia = true
        let isCurrent: () -> Bool = { [weak self, weak webView] in
            guard let self else { return false }
            return self.mediaGeneration == generation && self.server == server
                && webView === self.webView && webView?.url == current
                && UIApplication.shared.applicationState != .background
        }
        let completed: (Bool) -> Void = { [weak self] granted in
            guard let self else { decisionHandler(.deny); return }
            self.requestingMedia = false
            decisionHandler(granted && isCurrent() ? .grant : .deny)
        }
        MediaCaptureAuthorization.request(kind: kind, isCurrent: isCurrent, camera: { next in
            AVCaptureDevice.requestAccess(for: .video) { granted in
                DispatchQueue.main.async { next(granted) }
            }
        }, microphone: { next in
            AVAudioSession.sharedInstance().requestRecordPermission { granted in
                DispatchQueue.main.async { next(granted) }
            }
        }, completion: completed)
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, let source = message.frameInfo.request.url, server?.contains(source) == true,
              let current = webView?.url, server?.contains(current) == true,
              let object = message.body as? [String: Any] else { return }
        if let kind = object["type"] as? String, ["udpDirect", "directTest"].contains(kind),
           message.webView === webView, let device = activeP2p,
           device.containsNativePage(source), device.containsNativePage(current),
           let raw = object["raw"] as? String {
            nativeDirect.handle(kind, raw: raw)
        }
        else if object["type"] as? String == "directResource", message.webView === webView,
                let device = activeP2p, device.containsNativePage(source), device.containsNativePage(current) {
            directResources.receive(object, origin: device.server.origin)
        }
        else if object["type"] as? String == "p2p", message.webView === webView, activeP2p != nil,
                let request = object["request"] as? [String: Any], request["type"] as? String == "settings" { showSetup() }
        else if object["type"] as? String == "systemSpeech", let request = object["request"] as? [String: Any],
           UIApplication.shared.applicationState != .background, message.webView === webView {
            let generation = mediaGeneration
            let target = webView
            systemSpeech.handle(request) { [weak self, weak target] result in
                guard let self, self.mediaGeneration == generation, let target, target === self.webView,
                      target.url == current, let data = try? JSONSerialization.data(withJSONObject: result),
                      let json = String(data: data, encoding: .utf8),
                      let encoded = try? JSONSerialization.data(withJSONObject: [json]),
                      let array = String(data: encoded, encoding: .utf8) else { return }
                target.evaluateJavaScript("window.WorkStepSpeech?.onmessage?.({data: \(array)[0]})")
            }
        }
        else if object["type"] as? String == "notify" { notifications.receive(object) }
        else if object["type"] as? String == "diagnostic", let code = object["code"] as? String,
                ["TypeError", "SyntaxError", "ReferenceError", "RangeError", "resource-error", "unhandled-rejection", "csp"].contains(code) {
            diagnostics.record("网页诊断：" + code)
        }
    }
}

private final class WeakScriptHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}
