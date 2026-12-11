"""Exercise diagnostic evidence using Chromium with no available ICE candidates."""
import pytest

from tests import test_webrtc_browser_e2e as browser_suite


@pytest.mark.timeout(180)
@pytest.mark.asyncio
async def test_direct_connection_diagnostics(tmp_path, monkeypatch, caplog):
    previous = browser_suite._build_node_runner

    def runner():
        source = previous()
        marker = '    if (screenshotDir) {\n      // Also capture remote read-only'
        assert marker in source
        injection = r'''
    const failedPage = await context.newPage();
    await failedPage.addInitScript(() => {
      localStorage.setItem('workstep.locale', JSON.stringify({state:{locale:'zh-CN'}}));
      const NativePeer = window.RTCPeerConnection;
      window.RTCPeerConnection = class extends NativePeer {
        constructor(config) { super({...config, iceTransportPolicy:'relay', iceServers:[]}); }
      };
    });
    await failedPage.setViewportSize({width:390,height:844});
    await failedPage.goto(cfg.p2pUrl+'#pair_key='+encodeURIComponent(cfg.pairKey));
    await failedPage.locator('.pair-stage-summary[data-failed="true"]').waitFor({timeout:30000});
    const failure = await failedPage.locator('.webrtc-pair-error').textContent();
    if (!failure.includes('未收集到可用网络地址')) throw new Error('Missing local candidate diagnosis: '+failure);
    const details = failedPage.locator('.webrtc-diagnostics');
    if (await details.evaluate(el=>el.open)) throw new Error('Failure diagnostics must start collapsed');
    const collapsedHeight = (await failedPage.locator('.webrtc-pair-card').boundingBox()).height;
    await details.locator('summary').click();
    const scroll = details.locator('.pair-diagnostic-scroll');
    if (!await scroll.evaluate(el=>el.scrollHeight>el.clientHeight)) throw new Error('Expected scrollable connection diagnostics');
    if ((await failedPage.locator('.webrtc-pair-card').boundingBox()).height<=collapsedHeight) throw new Error('Expected compact collapsed card');
    await details.locator('.copy-diagnostics').waitFor();
    if (!await details.locator('.webrtc-stage-list li').count()) throw new Error('Missing completed stages');
    const evidence = await details.textContent();
    if (!evidence.includes('本地 0 · 映射 0') || !evidence.includes('/ws/webrtc/client')) throw new Error('Missing ICE/signaling evidence');
    if (evidence.includes(cfg.pairKey) || evidence.includes('session_token=')) throw new Error('Credentials exposed in diagnostics');
    for (const viewport of [{width:320,height:568},{width:390,height:844}]) {
      await failedPage.setViewportSize(viewport);
      await failedPage.locator('.webrtc-pair-footer').scrollIntoViewIfNeeded();
      const geometry = await failedPage.evaluate(()=>({
        overflow:document.documentElement.scrollWidth>innerWidth,
        footer:document.querySelector('.webrtc-pair-footer').getBoundingClientRect().bottom,
        height:innerHeight,
      }));
      if (geometry.overflow || geometry.footer>geometry.height+1) throw new Error('Diagnostic mobile layout inaccessible');
      if (screenshotDir) await failedPage.screenshot({path:path.join(screenshotDir,'diagnostics-failed-'+viewport.width+'.png')});
    }
    await failedPage.close();
'''
        return source.replace(marker, injection + marker)

    monkeypatch.setattr(browser_suite, '_build_node_runner', runner)
    await browser_suite.test_chromium_direct_webrtc_p2p_e2e(
        tmp_path, monkeypatch, caplog, done_timeout=120,
    )
