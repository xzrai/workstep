// __workstepOrigin is supplied as a JSON string by the native shell.
(() => {
  if (window.top !== window || location.origin !== __workstepOrigin) return;
  const send = value => window.webkit.messageHandlers.workstep.postMessage(value);
  Object.defineProperty(window, 'WorkStepIOS', { value: Object.freeze({
    postMessage(raw) {
      if (typeof raw !== 'string' || raw.length > 65536) return;
      try { const value = JSON.parse(raw); if (value && typeof value === 'object') send(value); } catch {}
    }
  }) });
  Object.defineProperty(window, 'WorkStepSpeech', { value: Object.seal({
    onmessage: null,
    postMessage(raw) {
      if (typeof raw !== 'string' || raw.length > 65536) return;
      try {
        const request = JSON.parse(raw);
        if (request && typeof request === 'object') send({ type: 'systemSpeech', request });
      } catch {}
    }
  }) });
  if (typeof __workstepP2pEntry === 'string' && __workstepP2pEntry &&
      (location.pathname === __workstepP2pEntry.slice(0, -1) || location.pathname.startsWith(__workstepP2pEntry))) {
    for (const [name, type] of [['WorkStepUdpDirect', 'udpDirect'], ['WorkStepTcpProbe', 'directTest']]) {
      Object.defineProperty(window, name, { value: Object.seal({
        onmessage: null,
        postMessage(raw) {
          // The shared transport falls back to base64 when ArrayBuffer is unsupported.
          if (typeof raw !== 'string') throw new TypeError('String payload required');
          if (raw.length > (type === 'udpDirect' ? 24 * 1024 * 1024 : 2048)) return;
          send({ type, raw });
        }
      }) });
    }
    if (typeof __workstepResourceBase === 'string') {
      Object.defineProperty(window, 'WorkStepDirectResources', { value: Object.freeze({ baseURL: __workstepResourceBase }) });
      window.addEventListener('workstep:direct-native-resource', event => {
        const { id, path } = event.detail || {};
        if (typeof id !== 'string' || typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//')) return;
        void (async () => {
          const transport = window.__workstepDirect?.handle?.transport;
          if (!transport?.isOpen) throw new Error('Direct connection closed');
          const response = await transport.fetch(path);
          const bytes = new Uint8Array(await response.arrayBuffer());
          if (bytes.byteLength > 64 * 1024 * 1024) throw new Error('Resource too large');
          const parts = [];
          for (let i = 0; i < bytes.length; i += 8192) parts.push(String.fromCharCode(...bytes.subarray(i, i + 8192)));
          send({ type: 'directResource', id, status: response.status, contentType: response.headers.get('content-type') || 'application/octet-stream', body: btoa(parts.join('')) });
        })().catch(() => send({ type: 'directResource', id, status: 503, contentType: 'text/plain', body: '' }));
      });
    }
    Object.defineProperty(window, 'WorkStepP2p', { value: Object.freeze({
      postMessage(raw) {
        if (typeof raw !== 'string' || raw.length > 2048) return;
        if (raw === 'settings') send({ type: 'p2p', request: { type: 'settings' } });
      }
    }) });
  }
  window.addEventListener('error' , event => {
    const allowed = ['TypeError', 'SyntaxError', 'ReferenceError', 'RangeError'];
    const code = allowed.includes(event.error?.name) ? event.error.name : 'resource-error';
    let path = '';
    try { const url = new URL(event.filename || event.target?.src || '', location.origin);
      if (url.origin === location.origin) path = url.pathname; } catch {}
    send({ type: 'diagnostic', code, path, line: Number(event.lineno) || 0 });
  }, true);
  window.addEventListener('unhandledrejection', () => send({ type: 'diagnostic', code: 'unhandled-rejection' }));
  window.addEventListener('securitypolicyviolation', event => {
    const directives = ['script-src', 'script-src-elem', 'connect-src', 'style-src', 'img-src', 'default-src'];
    send({ type: 'diagnostic', code: 'csp', directive: directives.includes(event.effectiveDirective) ? event.effectiveDirective : 'other' });
  });
})();
