/* Only controlled /p2p/<device>/ clients can route resources to their own peer. */
function directRoute(value, clientValue) {
  const client=new URL(clientValue),url=new URL(value);
  const match=client.pathname.match(/^\/p2p\/([A-Za-z0-9._-]{1,128})(?:\/|$)/);
  if(!match||url.origin!==client.origin)return null;
  const prefix='/p2p/'+match[1]+'/__host';
  let path=url.pathname;
  let bypassCache=false;
  if(path.startsWith(prefix+'/')){
    path=path.slice(prefix.length);
    const retryMatch=path.match(/^\/__r\d+(\/.*)$/);
    if(retryMatch){path=retryMatch[1];bypassCache=true;}
  }
  else if(path.startsWith('/p2p/')||path.startsWith('/p2p-bootstrap/')||path.startsWith('/api/webrtc/')||path.startsWith('/ws/webrtc/'))return null;
  return {device:match[1],path:path+url.search,key:new URL(prefix+path+url.search,url.origin).href,bypassCache};
}
const BOOTSTRAP_CACHE='workstep-p2p-bootstrap-v1';
const SHELL_TIMEOUT_MS=2000;
async function putBootstrapCache(cache,key,response){
  try{
    await cache.put(key,response.clone());
    const keys=await cache.keys();
    for(const item of keys.slice(0,Math.max(0,keys.length-12)))await cache.delete(item);
  }catch{/* Storage restrictions must not prevent bootstrap loading. */}
}
function isP2pShellNav(request,url){
  if(request.mode!=='navigate')return false;
  if(url.pathname==='/p2p/rtc-worker.js'||url.pathname.includes('/__host/'))return false;
  return /^\/p2p\/[A-Za-z0-9._-]{1,128}(?:\/|$)/.test(url.pathname);
}
function isBootstrapAsset(url){
  return url.pathname==='/p2p-bootstrap/bootstrap.js'||url.pathname==='/p2p-bootstrap/style.css';
}
async function fetchWithCachedFallback(request,cacheKey,validate){
  const cache=typeof caches!=='undefined'?await caches.open(BOOTSTRAP_CACHE).catch(()=>null):null;
  const cached=cache?await cache.match(cacheKey).catch(()=>null):null;
  const network=fetch(request).then(res=>{
    if(cache&&res.ok&&(!validate||validate(res)))void putBootstrapCache(cache,cacheKey,res);
    return res;
  });
  if(!cached)return network;
  return new Promise((resolve,reject)=>{
    let done=false;
    const timer=setTimeout(()=>{if(!done){done=true;resolve(cached);}},SHELL_TIMEOUT_MS);
    network.then(res=>{
      clearTimeout(timer);
      if(!done){done=true;resolve(res.ok?res:cached);}
    },err=>{
      clearTimeout(timer);
      if(!done){done=true;resolve(cached);}
      void err;
    });
  });
}
self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
self.addEventListener('fetch',event=>{
  if(event.request.method!=='GET')return;
  const url=new URL(event.request.url);
  const sameOrigin=!self.location?.origin||url.origin===self.location.origin;
  if(sameOrigin&&isBootstrapAsset(url)){
    event.respondWith((async()=>{
      const cache=typeof caches!=='undefined'?await caches.open(BOOTSTRAP_CACHE).catch(()=>null):null;
      if(url.searchParams.has('v')){
        const cached=cache?await cache.match(url.href).catch(()=>null):null;
        if(cached)return cached;
        const res=await fetch(event.request);
        if(cache&&res.ok)await putBootstrapCache(cache,url.href,res);
        return res;
      }
      return fetchWithCachedFallback(event.request,url.href);
    })());
    return;
  }
  if(sameOrigin&&isP2pShellNav(event.request,url)){
    const shellKey=new URL('/p2p-bootstrap/__shell__.html',url.origin).href;
    event.respondWith(fetchWithCachedFallback(event.request,shellKey,res=>(res.headers.get('content-type')||'').includes('text/html')));
    return;
  }
  const hostMatch=sameOrigin?url.pathname.match(/^\/p2p\/([A-Za-z0-9._-]{1,128})\/__host\//):null;
  if(!event.clientId&&!hostMatch)return;
  if(event.request.mode==='navigate'&&!url.pathname.includes('/__host/'))return;
  event.respondWith((async()=>{
    let client=event.clientId?await self.clients.get(event.clientId):undefined;
    if(!client&&hostMatch&&self.clients.matchAll){
      const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
      client=windows.find(item=>{try{const parsed=new URL(item.url);return parsed.origin===url.origin&&parsed.pathname.startsWith('/p2p/'+hostMatch[1]+'/');}catch{return false;}});
    }else if(client&&client.type!=='window'){
      const device=new URL(client.url).pathname.match(/^\/p2p\/([^/]+)\//)?.[1];
      const windows=await self.clients.matchAll({type:'window'});
      client=windows.find(item=>new URL(item.url).pathname.startsWith('/p2p/'+device+'/'));
    }
    const route=client&&directRoute(event.request.url,client.url);
    if(!route)return fetch(event.request);
    const cacheable=/^\/assets\/.+[.-][A-Za-z0-9_-]{8,}\.[^/]+(?:\?|$)/.test(route.path);
    const cache=cacheable?await caches.open('workstep-direct-assets-v1-'+route.device).catch(()=>null):null;
    const cached=!route.bypassCache&&cache&&await cache.match(route.key).catch(()=>null);
    if(cached&&cached.ok)return cached;
    let finishStream;
    const streamDone=new Promise(resolve=>{finishStream=resolve;});
    const response=await new Promise(resolve=>{
      const channel=new MessageChannel();
      let timer,controller,pendingPull,finished=false;
      const cleanup=()=>{clearTimeout(timer);finished=true;event.request.signal.removeEventListener('abort',abort);channel.port1.close();finishStream();};
      const fail=()=>{
        if(finished)return;
        channel.port1.postMessage({type:'cancel'});
        if(controller)controller.error(new Error('Direct resource interrupted'));
        else resolve(new Response('Direct resource unavailable',{status:503}));
        pendingPull?.();cleanup();
      };
      const abort=()=>fail();
      const arm=()=>{clearTimeout(timer);timer=setTimeout(fail,60000);};
      event.request.signal.addEventListener('abort',abort,{once:true});
      arm();
      channel.port1.onmessage=message=>{
        const value=message.data;
        clearTimeout(timer);
        if(value.error){fail();return;}
        if(value.stream){
          if(typeof event.waitUntil==='function')event.waitUntil(streamDone);
          const body=new ReadableStream({
            start(value){controller=value;},
            pull(){
              return new Promise(resolve=>{pendingPull=resolve;arm();channel.port1.postMessage({type:'pull'});});
            },
            cancel(){channel.port1.postMessage({type:'cancel'});pendingPull?.();cleanup();}
          });
          resolve(new Response(body,{status:value.status,headers:value.headers}));
        }else if(value.chunk){
          controller.enqueue(new Uint8Array(value.chunk));pendingPull?.();pendingPull=null;
        }else if(value.done){
          controller.close();pendingPull?.();cleanup();
        }else{
          resolve(new Response(value.body,{status:value.status,headers:value.headers}));cleanup();
        }
      };
      channel.port1.onmessageerror=fail;
      client.postMessage({type:'workstep:direct-resource',streaming:true,path:route.path,range:event.request.headers.get('Range')||undefined},[channel.port2]);
    });
    if(cache&&response.ok){
      const copy=response.clone();
      const cacheWork=(async()=>{
        try{
          await cache.put(route.key,copy);
          const keys=await cache.keys();
          for(const key of keys.slice(0,Math.max(0,keys.length-128)))await cache.delete(key);
        }catch{/* Storage restrictions must not prevent direct loading. */}
      })();
      if(typeof event.waitUntil==='function')event.waitUntil(cacheWork);
    }
    return response;
  })());
});
