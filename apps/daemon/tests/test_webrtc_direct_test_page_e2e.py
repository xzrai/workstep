"""Real authenticated IPv4 test sessions and mobile test-page layout."""
import pytest
from tests import test_webrtc_browser_e2e as browser_suite


@pytest.mark.timeout(180)
@pytest.mark.asyncio
async def test_direct_test_page(tmp_path, monkeypatch, caplog):
    import aioice.ice
    from services.webrtc_p2p import client as client_module
    created_multi = []
    original_peer = client_module.WebRtcPeerSession
    def create_peer(**options):
        peer = original_peer(**options)
        if options.get('multi_port_probe'):
            created_multi.append(peer)
        return peer
    monkeypatch.setattr(client_module, 'WebRtcPeerSession', create_peer)
    original_addresses = aioice.ice.get_host_addresses
    # IPv6 must fail on an IPv4-only host instead of silently falling back.
    monkeypatch.setattr(aioice.ice, 'get_host_addresses', lambda use_ipv4, use_ipv6: original_addresses(use_ipv4=use_ipv4, use_ipv6=False))
    previous = browser_suite._build_node_runner

    def runner():
        source = previous()
        marker = "    const previewUrl = new URL('file-preview', cfg.p2pUrl);"
        assert marker in source
        injection = r'''
    const testPage = await context.newPage();
    await testPage.addInitScript(() => {
      // The status assertions below target the Simplified Chinese bootstrap.
      localStorage.setItem('workstep.locale', JSON.stringify({state: {locale: 'zh-CN'}}));
      Object.defineProperty(navigator, 'clipboard', { value: { async writeText(text) { window.directTestReport = text; } } });
    });
    await testPage.goto(cfg.p2pUrl+'?direct_test=1#pair_key='+encodeURIComponent(cfg.pairKey));
    const lan = testPage.locator('[data-method=lan]');
    const ipv6 = testPage.locator('[data-method=ipv6]');
    const tcp = testPage.locator('[data-method=tcp]');
    await lan.locator('summary').click();
    await lan.locator('[data-run]').click();
    await testPage.getByRole('status').filter({hasText:'测试完成'}).waitFor({timeout:30000});
    if (await lan.getAttribute('data-result') !== 'success') throw new Error(await lan.innerText());
    await lan.locator('[data-copy]').click();
    const directReport = await testPage.evaluate(() => window.directTestReport);
    if (JSON.parse(directReport).method !== 'lan' || directReport.includes(cfg.pairKey)) throw new Error('Invalid copy report');
    if ((await testPage.content()).includes(cfg.pairKey)) throw new Error('Secret appears in page markup');
    const multi = testPage.locator('[data-method=webrtc-multi]');
    await multi.locator('summary').click();
    if (await testPage.evaluate(() => Boolean(window.WorkStepUdpDirect))) throw new Error('Native bridge unexpectedly present');
    await testPage.route('**/api/webrtc/config?*', async route => {
      await new Promise(resolve => setTimeout(resolve, 600));
      await route.continue();
    });
    await multi.locator('[data-run]').click();
    await multi.locator('.direct-test-method-state').filter({hasText:'测试中'}).waitFor();
    if (screenshotDir) await testPage.screenshot({path:path.join(screenshotDir,'direct-test-multi-running-390.png'),fullPage:true});
    await testPage.getByRole('status').filter({hasText:'测试完成'}).waitFor({timeout:55000});
    await testPage.unroute('**/api/webrtc/config?*');
    // This fixture has only local addresses. It must never claim public IPv4 punching succeeded.
    if (await multi.getAttribute('data-result') !== 'unverified') throw new Error('Local path incorrectly verified as IPv4 punch');
    await multi.locator('[data-copy]').click();
    const multiReport = JSON.parse(await testPage.evaluate(() => window.directTestReport));
    if (multiReport.multiPort.started !== 4 || multiReport.multiPort.failed !== 4) throw new Error('Missing multi-port evidence');
    if (multiReport.ice.stage !== 'authentication' || multiReport.ice.channelState !== 'open') throw new Error('Real multi-port sessions did not reach authentication');
    if (JSON.stringify(multiReport).includes(cfg.pairKey)) throw new Error('Secret in multi report');
    if (screenshotDir) fs.writeFileSync(path.join(screenshotDir,'multi-report.json'),JSON.stringify(multiReport,null,2));
    for (const width of [320,390,1024]) {
      await testPage.setViewportSize({width,height:844});
      if (await testPage.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Test page overflows');
      if (screenshotDir) await testPage.screenshot({path:path.join(screenshotDir,'direct-test-'+width+'.png'),fullPage:true});
    }
    await lan.locator('summary').click();
    await ipv6.locator('summary').click();
    await ipv6.locator('[data-run]').click();
    await testPage.locator('[data-method=ipv6][data-result=failed]').waitFor({timeout:30000});
    if (!await ipv6.evaluate(el=>el.open)) throw new Error('Failure evidence hidden');
    await testPage.setViewportSize({width:320,height:568});
    if (await testPage.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Failure details overflow');
    if (screenshotDir) await testPage.screenshot({path:path.join(screenshotDir,'direct-test-ipv6-failed-320.png'),fullPage:true});
    await ipv6.locator('[data-run]').click();
    await testPage.locator('button.cancel').click();
    await testPage.getByRole('status').filter({hasText:'已停止'}).waitFor();
    await ipv6.locator('summary').click();
    await tcp.locator('summary').click();
    if (await tcp.getAttribute('data-result') !== 'skipped'
        || await tcp.locator('[data-run]').isVisible()
        || !(await tcp.locator('p').innerText()).trim()) throw new Error('Unavailable native TCP test was not explained');
    await tcp.locator('[data-copy]').click();
    const tcpReport = JSON.parse(await testPage.evaluate(() => window.directTestReport));
    if (tcpReport.method !== 'tcp' || tcpReport.result !== 'skipped'
        || tcpReport.message !== await tcp.locator('p').innerText()) throw new Error('Native TCP availability report mismatch');
    await testPage.setViewportSize({width:390,height:844});
    if (screenshotDir) await testPage.screenshot({path:path.join(screenshotDir,'direct-test-tcp-390.png')});
    await testPage.close();
'''
        return source.replace(marker, injection + marker)

    monkeypatch.setattr(browser_suite, '_build_node_runner', runner)
    await browser_suite.test_chromium_direct_webrtc_p2p_e2e(tmp_path, monkeypatch, caplog, done_timeout=120)
    assert len(created_multi) == 4
    assert all(peer._closed for peer in created_multi)
