const assert = require('node:assert/strict')
const test = require('node:test')
const fs = require('node:fs/promises')
const path = require('node:path')
const http = require('node:http')
const crypto = require('node:crypto')
const tar = require('tar')
const scratch=process.env.WORKSTEP_TEST_TMP_DIR||path.resolve(__dirname,'../../../tmp')

function entry(name, link) {
  const header = Buffer.alloc(512)
  header.write(name, 0, 100)
  for (const [offset, width, value] of [[100,8,0o755],[108,8,0],[116,8,0],[124,12,0],[136,12,0]]) {
    header.write(value.toString(8).padStart(width-1,'0')+'\0', offset, width)
  }
  header.fill(32,148,156)
  header.write('2',156)
  header.write(link,157,100)
  header.write('ustar\0',257,6)
  header.write('00',263,2)
  const sum=header.reduce((a,b)=>a+b,0)
  header.write(sum.toString(8).padStart(6,'0')+'\0 ',148,8)
  return header
}

for (const sync of [false,true]) test(`tar rejects symlink-chain escape (${sync?'sync':'async'})`, async () => {
  const root=await fs.mkdtemp(path.join(scratch,'tar-security-'))
  try {
    const cwd=path.join(root,'extract'), outside=path.join(root,'outside'), file=path.join(root,'attack.tar')
    await fs.mkdir(cwd); await fs.mkdir(outside)
    await fs.writeFile(file,Buffer.concat([entry('alias','.'),entry('escape','alias/../outside'),Buffer.alloc(1024)]))
    try {
      if(sync&&tar.extractSync)tar.extractSync({file,cwd})
      else await tar.extract({file,cwd,...(sync?{sync:true}:{})})
    } catch (error) { if(!String(error).match(/link|path|entry/i))throw error }
    const escaped=await fs.realpath(path.join(cwd,'escape')).catch(()=>null)
    console.log('PPV_REACHED')
    assert.notEqual(escaped,outside,'archive must not create a symlink resolving outside the extraction root')
  } finally { await fs.rm(root,{recursive:true,force:true}) }
})

test('node-gyp downloads, checksums and filters headers using the installed tar', async () => {
  const root=await fs.mkdtemp(path.join(scratch,'gyp-headers-'))
  let server
  try {
    const version='24.18.0', folder=`node-v${version}`
    const source=path.join(root,'source'), headers=path.join(source,folder,'include/node')
    await fs.mkdir(headers,{recursive:true})
    await fs.writeFile(path.join(headers,'node.h'),'verified header\n')
    await fs.writeFile(path.join(headers,'ignored.txt'),'not a header')
    const file=path.join(root,'headers.tar.gz')
    await tar.create({cwd:source,file,gzip:true},[folder])
    const archive=await fs.readFile(file), lib=Buffer.from('fixture node.lib')
    const hash=bytes=>crypto.createHash('sha256').update(bytes).digest('hex')
    const sums=[`${hash(archive)}  ${folder}-headers.tar.gz`,...['win-x64','win-arm64','win-x86'].map(p=>`${hash(lib)}  ${p}/node.lib`)].join('\n')
    server=http.createServer((req,res)=>res.end(req.url.endsWith('SHASUMS256.txt')?sums:req.url.endsWith('node.lib')?lib:archive))
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve))
    const gyp=require('node-gyp')()
    gyp.devDir=path.join(root,'installed')
    gyp.opts={'dist-url':`http://127.0.0.1:${server.address().port}`,noproxy:'*',arch:'x64'}
    await require('node-gyp/lib/install')(gyp,[version])
    assert.equal(await fs.readFile(path.join(gyp.devDir,version,'include/node/node.h'),'utf8'),'verified header\n')
    assert.equal(await fs.stat(path.join(gyp.devDir,version,'include/node/ignored.txt')).then(()=>true,()=>false),false)
  } finally { if(server)await new Promise(resolve=>server.close(resolve)); await fs.rm(root,{recursive:true,force:true}) }
})

test('Windows batch forwarding cannot execute injected arguments', {skip:process.platform!=='win32'}, async () => {
  const root=await fs.mkdtemp(path.join(scratch,'workstep-spawn-'))
  try {
    const command=path.join(root,'forward.cmd'), sentinel=path.join(root,'injected.txt')
    await fs.writeFile(command,'@echo off\r\necho %*\r\n')
    const result=require('cross-spawn').sync(command,['" & echo INJECTED>injected.txt & "'],{cwd:root,encoding:'utf8'})
    assert.ifError(result.error)
    assert.equal(result.status,0)
    assert.equal(await fs.stat(sentinel).then(()=>true,()=>false),false)
    assert.throws(()=>require('cross-spawn').sync(command,['bad\nargument'],{cwd:root}),TypeError)
  } finally { await fs.rm(root,{recursive:true,force:true}) }
})

test('node-gyp adaptation is idempotent and refuses unknown source', () => {
  const {adapt}=require('../scripts/patch-node-gyp-tar.cjs')
  const source=require('node:fs').readFileSync(require.resolve('node-gyp/lib/install'),'utf8')
  assert.equal(adapt(source),source)
  assert.throws(()=>adapt('unknown extraction implementation'),/Unknown node-gyp/)
})
