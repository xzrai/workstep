import test from 'node:test';
import assert from 'node:assert/strict';
import { workspace, serverOrigin, redeemTarget } from '../client.mjs';

function fixture() {
  const data = new Map(), calls = [];
  const store = { getItem: async k => data.get(k), setItem: async (k,v) => data.set(k,v), removeItem: async k => data.delete(k) };
  const task = { id:'T-17', title:'核对', workflow_id:'W', status:'running', creator_id:'U', created_at:new Date().toISOString() };
  let lose = false;
  const api = async (path, body) => {
    calls.push([path, body]);
    if (path.startsWith('/task/create')) {
      if (lose) throw Error('offline');
      return task;
    }
    if (path.startsWith('/task/list')) return {tasks:[task]};
    if (path.startsWith('/task/T-17/history')) return {messages: []};
    if (path.startsWith('/task/T-17')) return task;
    throw Error(path);
  };
  return { calls, lose: () => { lose=true }, open: (user='U') => workspace(api,store,['https://host',user,'D','P']) };
}
test('重开后读取相同任务且不重发创建', async () => {
  const f=fixture();
  await f.open().create('W','核对','内容',true);
  assert.equal((await f.open().restore()).detail.id,'T-17');
  assert.deepEqual(f.calls.map(c => c[0].split('?')[0]), ['/task/create','/task/T-17','/task/T-17/history']);
  assert.equal((await f.open('other').restore()).detail,undefined);
});
test('提交回执丢失仅查询候选，由用户确认后恢复',async () => {
  const f=fixture(); f.lose();
  await assert.rejects(f.open().create('W','核对','内容',true));
  await assert.rejects(f.open().create('W','核对','内容',true));
  const client=f.open();
  assert.equal((await client.restore()).candidates[0].id,'T-17');
  assert.deepEqual(f.calls.map(([path]) => path.split('?')[0]), ['/task/create', '/task/list']);
  await assert.rejects(client.select('unlisted'));
  await client.select('T-17');
  assert.equal((await client.restore()).detail.id,'T-17');
  assert.equal(f.calls.filter(c=>c[0].startsWith('/task/create')).length,1);
});
test('使用所选设备同源工作区兑换，拒绝其他目标',()=>{
  assert.equal(serverOrigin('https://host/'),'https://host');
  for (const url of ['https://name:pw@host','https://host/?k=123','https://host/web']) assert.throws(()=>serverOrigin(url));
  assert.equal(redeemTarget('https://host','D','/workspace/D/'),'https://host/workspace/D');
  for (const url of ['https://other/workspace/D/','/workspace/E/','/p2p/D/']) assert.throws(()=>redeemTarget('https://host','D',url));
});
