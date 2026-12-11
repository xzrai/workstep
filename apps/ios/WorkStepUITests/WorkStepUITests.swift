import XCTest
import Network

final class WorkStepUITests: XCTestCase {
    override func setUpWithError() throws { continueAfterFailure = false }

    func testEmptyAddressCannotSubmitAndInvalidAddressStaysEditable() {
        let app = XCUIApplication()
        app.launchArguments = ["-server", "", "-p2p_active_url", ""]
        app.launch()
        app.buttons["网关地址"].tap()
        let address = app.textFields["serverAddress"]
        XCTAssertTrue(address.waitForExistence(timeout: 5))
        let connect = app.buttons["connectServer"]
        XCTAssertFalse(app.buttons["addServer"].isEnabled)
        XCTAssertFalse(connect.exists)
        address.tap(); address.typeText("not-a-url")
        XCTAssertTrue(connect.isEnabled)
        connect.tap()
        XCTAssertTrue(app.staticTexts["请输入 HTTP 或 HTTPS 服务根地址，不包含账号、路径或查询参数。"].waitForExistence(timeout: 3))
        XCTAssertTrue(address.isEnabled)
    }

    func testConnectWebViewAndToggleNativeNavigation() throws {
        let fixture = try WebFixture()
        defer { fixture.stop() }
        let ready = expectation(description: "fixture listening")
        fixture.start { ready.fulfill() }
        wait(for: [ready], timeout: 5)

        let app = XCUIApplication()
        app.launchArguments = ["-server", "", "-p2p_active_url", ""]
        addUIInterruptionMonitor(withDescription: "notification permission") { alert in
            for title in ["Don’t Allow", "Don't Allow", "不允许"] where alert.buttons[title].exists {
                alert.buttons[title].tap(); return true
            }
            return false
        }
        app.launch()
        app.buttons["网关地址"].tap()
        let address = app.textFields["serverAddress"]
        XCTAssertTrue(address.waitForExistence(timeout: 5))
        address.tap(); address.typeText("http://127.0.0.1:\(fixture.port)")
        app.buttons["connectServer"].tap()
        let home = app.webViews.staticTexts["WorkStep 测试工作台"]
        XCTAssertTrue(home.waitForExistence(timeout: 15))
        let floating = app.buttons["navigationFloat"]
        floating.tap()
        // The first tap can be consumed by the notification permission interruption.
        let menu = app.webViews.staticTexts["测试项目导航"]
        if !menu.waitForExistence(timeout: 2) { floating.tap() }
        XCTAssertTrue(menu.waitForExistence(timeout: 3))
        floating.tap()
        XCTAssertTrue(menu.waitForNonExistence(timeout: 3))
        floating.press(forDuration: 1)
        XCTAssertTrue(app.buttons["查看日志"].waitForExistence(timeout: 3))
        app.buttons["查看日志"].tap()
        XCTAssertTrue(app.buttons["完成"].waitForExistence(timeout: 3))
        app.buttons["完成"].tap()
        XCTAssertTrue(home.exists)
    }

    func testAddSwitchAndDeleteServiceAddress() throws {
        let fixture = try WebFixture()
        defer { fixture.stop() }
        let ready = expectation(description: "fixture listening")
        fixture.start { ready.fulfill() }
        wait(for: [ready], timeout: 5)

        let app = XCUIApplication()
        app.launchArguments = ["-server", "", "-p2p_active_url", ""]
        addUIInterruptionMonitor(withDescription: "notification permission") { alert in
            for title in ["Don’t Allow", "Don't Allow", "不允许"] where alert.buttons[title].exists {
                alert.buttons[title].tap(); return true
            }
            return false
        }
        app.launch()
        app.buttons["网关地址"].tap()
        let address = app.textFields["serverAddress"]
        XCTAssertTrue(address.waitForExistence(timeout: 5))
        address.tap(); address.typeText("http://127.0.0.1:\(fixture.port)")
        app.buttons["addServer"].tap()
        let origin = "http://127.0.0.1:\(fixture.port)"
        let saved = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", origin)).firstMatch
        XCTAssertTrue(saved.waitForExistence(timeout: 3))
        XCTAssertFalse(app.webViews.staticTexts["WorkStep 测试工作台"].exists)
        app.buttons["switchServer"].tap()
        XCTAssertTrue(app.webViews.staticTexts["WorkStep 测试工作台"].waitForExistence(timeout: 15))

        app.buttons["navigationFloat"].press(forDuration: 1)
        XCTAssertTrue(app.buttons["修改服务地址"].waitForExistence(timeout: 3))
        app.buttons["修改服务地址"].tap()
        XCTAssertTrue(app.textFields["p2pLink"].waitForExistence(timeout: 5))
        app.buttons["网关地址"].tap()
        XCTAssertTrue(app.textFields["serverAddress"].waitForExistence(timeout: 5))
        let reopened = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", origin)).firstMatch
        XCTAssertTrue(reopened.waitForExistence(timeout: 3))
        app.buttons["delete-\(reopened.identifier)"].tap()
        XCTAssertFalse(app.buttons.matching(NSPredicate(format: "label CONTAINS %@", origin)).firstMatch.exists)
    }

    // Opt-in live verification. Credentials arrive through the simulator clipboard,
    // never a test argument, source constant, attachment or typed-text log.
    func testLiveGatewayP2pConnection() throws {
        guard ProcessInfo.processInfo.environment["WORKSTEP_IOS_LIVE_TEST"] == "1" else {
            throw XCTSkip("Live gateway verification requires explicit opt-in")
        }
        let app = XCUIApplication()
        if let entry = ProcessInfo.processInfo.environment["WORKSTEP_IOS_LIVE_ENTRY"] {
            app.launchArguments = ["-server", "", "-p2p_active_url", entry]
            app.launch()
        } else {
            guard UIPasteboard.general.hasStrings else { throw XCTSkip("No pairing link on simulator clipboard") }
            app.launchArguments = ["-server", "", "-p2p_active_url", ""]
            app.launch()
            let field = app.textFields["p2pLink"]
            XCTAssertTrue(field.waitForExistence(timeout: 5))
            field.tap(); field.press(forDuration: 1)
            let paste = app.menuItems["粘贴"]
            XCTAssertTrue(paste.waitForExistence(timeout: 3))
            paste.tap()
            app.buttons["保存"].tap()
            app.buttons["切换到所选连接"].tap()
        }
        let pairInput = app.webViews.secureTextFields.firstMatch
        _ = pairInput.waitForExistence(timeout: 8)
        let startup = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            !pairInput.exists || app.webViews.staticTexts["工作台资源加载失败，请重试。"].exists
        }, object: nil)
        _ = XCTWaiter.wait(for: [startup], timeout: 30)
        let loaded = !pairInput.exists && (app.webViews.buttons["打开导航"].exists || app.webViews.buttons["Open navigation"].exists)
        print("LIVE_GATEWAY_WORKSPACE_PAIR_FORM_CLOSED=\(loaded)")
        // Native controls remain available even if workbench startup fails.
        if !loaded { print("LIVE_GATEWAY_INITIAL_SCREEN=" + Self.liveDescription(app)) }
        if ProcessInfo.processInfo.environment["WORKSTEP_IOS_LIVE_WORKSPACE_ONLY"] == "1" {
            XCTAssertTrue(loaded, "Live workbench did not load")
            return
        }
        let floating = app.buttons["navigationFloat"]
        floating.press(forDuration: 1)
        XCTAssertTrue(app.buttons["直连测试"].waitForExistence(timeout: 5))
        app.buttons["直连测试"].tap()
        XCTAssertTrue(app.webViews.staticTexts["直连测试"].waitForExistence(timeout: 10))
        for title in ["UDP 多端口测试", "TCP 测试", "检测端口映射", "UDP 映射对照"] {
            app.webViews.buttons[title].tap()
            let finished = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: app.webViews.buttons["复制结果"])
            let result = XCTWaiter.wait(for: [finished], timeout: 75)
            print("LIVE_GATEWAY_TEST=\(title);FINISHED=\(result == .completed)")
            print("LIVE_GATEWAY_TEST_SCREEN=" + Self.liveDescription(app))
            if result != .completed { app.webViews.buttons["停止"].tap() }
        }
        UIPasteboard.general.string = ""
        XCTAssertTrue(loaded, "Live workbench did not load; inspect the recorded network outcomes")
    }

    private static func liveDescription(_ app: XCUIApplication) -> String {
        app.debugDescription.replacingOccurrences(of: "pair_key=[A-Za-z0-9_-]+", with: "pair_key=[redacted]", options: .regularExpression)
    }

    func testP2pLinkSavesAndOpensDevicePage() throws {
        let fixture = try WebFixture()
        defer { fixture.stop() }
        let ready = expectation(description: "fixture listening")
        fixture.start { ready.fulfill() }
        wait(for: [ready], timeout: 5)

        let app = XCUIApplication()
        app.launchArguments = ["-server", "", "-servers", "", "-p2p_active_url", ""]
        app.launch()
        let scan = app.buttons["scanP2p"]
        XCTAssertTrue(scan.waitForExistence(timeout: 5))
        scan.tap()
        XCTAssertTrue(app.buttons["取消"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["扫码添加 P2P 设备"].exists)
        app.buttons["取消"].tap()
        let field = app.textFields["p2pLink"]
        XCTAssertTrue(field.waitForExistence(timeout: 3))
        field.tap()
        let deviceName = "device-\(fixture.port)"
        field.typeText("http://127.0.0.1:\(fixture.port)/p2p/\(deviceName)/#pair_key=abcdefghijklmnopqrstuvwxyz123456")
        app.buttons["保存"].tap()
        app.buttons["切换到所选连接"].tap()
        XCTAssertTrue(app.webViews.staticTexts["WorkStep 测试工作台"].waitForExistence(timeout: 15))
        let nativeCheck = app.webViews.buttons["检查原生通道"]
        nativeCheck.tap()
        XCTAssertTrue(app.webViews.staticTexts["原生通道已响应"].waitForExistence(timeout: 5))
        app.webViews.buttons["检查原生资源"].tap()
        XCTAssertTrue(app.webViews.staticTexts["原生模块已加载"].waitForExistence(timeout: 5))
        XCUIDevice.shared.press(.home)
        app.activate()
        XCTAssertTrue(app.webViews.staticTexts["前台已恢复"].waitForExistence(timeout: 5))
        app.buttons["navigationFloat"].press(forDuration: 1)
        app.buttons["直连测试"].tap()
        XCTAssertTrue(app.webViews.staticTexts["直连测试"].waitForExistence(timeout: 10))
        for title in ["UDP 多端口测试", "UDP 映射对照", "TCP 测试", "检测端口映射"] {
            XCTAssertTrue(app.webViews.buttons[title].exists)
        }
        XCTAssertTrue(app.webViews.buttons["UDP 多端口测试"].isEnabled)
        let screenshot = XCTAttachment(screenshot: app.screenshot()); screenshot.name = "native-direct-test"; screenshot.lifetime = .keepAlways; add(screenshot)
        app.buttons["navigationFloat"].press(forDuration: 1)
        app.buttons["修改服务地址"].tap()
        let saved = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", deviceName)).firstMatch
        XCTAssertTrue(saved.waitForExistence(timeout: 3))
        XCTAssertFalse(saved.label.contains("pair_key"))
    }
}

/// A loopback-only fixture in the test runner; no real projects, credentials or daemon.
private final class WebFixture {
    private let listener: NWListener
    private let queue = DispatchQueue(label: "workstep.ios.ui-fixture")
    private var connections: [NWConnection] = []
    var port: UInt16 { listener.port!.rawValue }
    init() throws {
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any)
        listener = try NWListener(using: parameters)
    }
    func start(ready: @escaping () -> Void) {
        listener.stateUpdateHandler = { state in if case .ready = state { ready() } }
        listener.newConnectionHandler = { [weak self] connection in
            guard let self else { return }
            self.connections.append(connection)
            connection.start(queue: self.queue)
            self.receive(connection, accumulated: Data())
        }
        listener.start(queue: queue)
    }
    private func receive(_ connection: NWConnection, accumulated: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 8192) { [weak self] data, _, complete, error in
            guard let self else { return }
            let request = accumulated + (data ?? Data())
            if request.count > 16384 || error != nil { connection.cancel(); return }
            guard let text = String(data: request, encoding: .utf8), text.contains("\r\n\r\n") else {
                if complete { connection.cancel() } else { self.receive(connection, accumulated: request) }
                return
            }
            let health = text.hasPrefix("GET /api/health ")
            let body = health ? "{\"status\":\"ok\"}" : Self.page
            let bytes = Data(body.utf8)
            let headers = "HTTP/1.1 200 OK\r\nContent-Type: \(health ? "application/json" : "text/html; charset=utf-8")\r\nContent-Length: \(bytes.count)\r\nConnection: close\r\n\r\n"
            connection.send(content: Data(headers.utf8) + bytes, completion: .contentProcessed { _ in connection.cancel() })
        }
    }
    func stop() { queue.sync { listener.cancel(); connections.forEach { $0.cancel() } } }
    private static let page = """
    <!doctype html><html lang="zh"><meta name="viewport" content="width=device-width,initial-scale=1">
    <body><main id="root"><h1>WorkStep 测试工作台</h1>
    <p id="resume-result"></p><script>window.addEventListener('workstep:resume',()=>document.getElementById('resume-result').textContent='前台已恢复')</script>
    <button onclick="window.WorkStepUdpDirect.onmessage=()=>document.getElementById('bridge-result').textContent='原生通道已响应';window.WorkStepUdpDirect.postMessage(JSON.stringify({cmd:'prepare',secret:'invalid'}))">检查原生通道</button><p id="bridge-result"></p>
    <button onclick="window.__workstepDirect={handle:{transport:{isOpen:true,fetch:async path=>new Response(path.endsWith('/dep.js')?&quot;export const value='原生模块已加载';&quot;:&quot;import {value} from './dep.js';document.getElementById('resource-result').textContent=value;&quot;,{headers:{'content-type':'text/javascript'}})}}};import(window.WorkStepDirectResources.baseURL+'assets/test.js').catch(e=>document.getElementById('resource-result').textContent=e.message)">检查原生资源</button><p id="resource-result"></p>
    <button aria-controls="workstep-navigation" aria-expanded="false" onclick="this.setAttribute('aria-expanded','true');document.getElementById('workstep-navigation').hidden=false">打开导航</button>
    <aside id="workstep-navigation" hidden><p>测试项目导航</p>
    <button class="navigation-close" onclick="this.parentElement.hidden=true;document.querySelector('[aria-controls]').setAttribute('aria-expanded','false')">关闭导航</button></aside>
    </main></body></html>
    """
}
