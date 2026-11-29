import test from 'node:test'
import assert from 'node:assert/strict'
import {PlaybackDucker} from '../src/audio/playbackDucker'

test('playback ducks only after sustained activity and holds through brief word gaps', context=>{
 context.mock.timers.enable({apis:['setTimeout']})
 const changes:boolean[]=[],ducker=new PlaybackDucker(value=>changes.push(value))
 ducker.activity(true);context.mock.timers.tick(99)
 assert.deepEqual(changes,[])
 ducker.activity(false);context.mock.timers.tick(300)
 assert.deepEqual(changes,[],'a short click must not change playback')
 ducker.activity(true);context.mock.timers.tick(100)
 assert.deepEqual(changes,[true])
 ducker.activity(false);context.mock.timers.tick(200);ducker.activity(true)
 assert.deepEqual(changes,[true],'a word gap must not pump the volume')
 ducker.activity(false);context.mock.timers.tick(250)
 assert.deepEqual(changes,[true,false])
 ducker.reset()
})

test('recognized playback echo restores volume and blocks repeated ducking until a quiet gap',context=>{
 context.mock.timers.enable({apis:['setTimeout']})
 const changes:boolean[]=[],ducker=new PlaybackDucker(value=>changes.push(value))
 ducker.activity(true);context.mock.timers.tick(100);ducker.reject()
 assert.deepEqual(changes,[true,false])
 ducker.activity(true);context.mock.timers.tick(500)
 ducker.activity(false);context.mock.timers.tick(100);ducker.activity(true)
 assert.deepEqual(changes,[true,false])
 ducker.activity(false);context.mock.timers.tick(250)
 ducker.activity(true);context.mock.timers.tick(100)
 assert.deepEqual(changes,[true,false,true])
 ducker.reset()
})

test('missing recognition cannot leave playback ducked and teardown cancels every pending change',context=>{
 context.mock.timers.enable({apis:['setTimeout']})
 const changes:boolean[]=[],ducker=new PlaybackDucker(value=>changes.push(value))
 ducker.activity(true);context.mock.timers.tick(100);context.mock.timers.tick(1200)
 assert.deepEqual(changes,[true,false])
 ducker.activity(true);context.mock.timers.tick(3000)
 assert.deepEqual(changes,[true,false])
 ducker.reset();ducker.activity(true);ducker.reset();context.mock.timers.tick(5000)
 assert.deepEqual(changes,[true,false])
 ducker.activity(true);context.mock.timers.tick(100);ducker.reset()
 assert.deepEqual(changes,[true,false,true,false])
})
