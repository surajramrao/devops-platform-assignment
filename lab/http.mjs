// Constant-arrival HTTP driver, router and control loop. Targets are always loopback.
import assert from 'node:assert/strict';
import { fork } from 'node:child_process';
import { once } from 'node:events';
import http from 'node:http';
import { setTimeout as sleep } from 'node:timers/promises';

const log = data => console.log(JSON.stringify({utc:new Date().toISOString(), ...data}));
const children = new Set();
function get(port, path = '/') {
  return new Promise(resolve => {
    const req = http.get({host:'127.0.0.1', port, path, agent:http.globalAgent}, res => {
      res.resume();
      res.on('end', () => resolve([res.statusCode, res.headers['x-revision']]));
      res.on('error', () => resolve([599]));
    });
    req.setTimeout(2000, () => req.destroy());
    req.on('error', () => resolve([599]));
  });
}
async function boot(revision) {
  const child = fork(new URL('./fixture.mjs',import.meta.url),[revision]);
  children.add(child);
  child.once('exit', () => children.delete(child));
  const [port] = await once(child,'message', {signal:AbortSignal.timeout(15000)});
  assert.equal((await get(port,'/readyz'))[0],200);
  return {port,child};
}
async function stop(pods) {
  await Promise.all(pods.map(({child}) => {
    const done = once(child,'exit',{signal:AbortSignal.timeout(10000)});
    child.kill('SIGTERM');
    return done;
  }));
}
let active = [], cursor = 0, arrived = 0;
const edge = http.createServer(async (_, res) => {
  arrived++;
  const pod = active[cursor++ % active.length];
  const [status,rev] = await get(pod.port);
  res.writeHead(status,{'x-revision':rev || 'missing'});
  res.end();
});
edge.listen(0,'127.0.0.1');
await once(edge,'listening');
const port = edge.address().port;
const fleet = (revision,n) => Promise.all(Array.from({length:n}, () => boot(revision)));
async function load(phase, rps, seconds, target = () => port) {
  const start = performance.now(), latency = [], revisions = {}, pending = [];
  let errors = 0, sent = 0, maxLag = 0;
  const count = rps*seconds;
  while (sent < count) {
    const elapsed = performance.now()-start;
    while (sent < count && sent*1000/rps <= elapsed) {
      const due = start + sent*1000/rps;
      maxLag = Math.max(maxLag,performance.now()-due);
      pending.push(get(target(sent++)).then(([status,rev]) => {
        latency.push(performance.now()-due); // include scheduler lag
        revisions[rev] = (revisions[rev] || 0)+1;
        if (status !== 200) errors++;
      }));
    }
    await sleep(1);
  }
  await Promise.all(pending);
  const duration = performance.now()-start;
  latency.sort((a,b) => a-b);
  const result = {phase,rps,sent,errors,revisions,duration_ms:Math.round(duration),
    completed_rps:Math.round(sent*1000/duration),max_lag_ms:Math.ceil(maxLag),
    p95_ms:+latency[Math.ceil(.95*sent)-1].toFixed(2)};
  log(result);
  return result;
}
const healthy = m => m.sent >= 100 && m.errors/m.sent < .001 && m.p95_ms < 400;
async function release(revision, injectFailure = false) {
  const previous = active, green = await fleet(revision,2);
  const probe = await load('preview-'+revision,100,2,i => green[i%green.length].port);
  if (!healthy(probe)) {
    await stop(green);
    log({event:'preview_rejected',revision});
    return false;
  }
  active = green;
  log({event:'switch',revision});
  if (injectFailure) {
    await Promise.all(green.map(p => get(p.port, '/inject-fault')));
  }
  const sample = await load('post-switch-'+revision,100,2);
  if (!healthy(sample)) {
    active = previous;
    log({event:'automatic_rollback',revision,reason:'post-switch gate failed'});
    await stop(green);
    return false;
  }
  await stop(previous);
  return true;
}
async function scaleFor(seconds) {
  const start = performance.now();
  let last = start, prior = arrived, lowSamples = 0;
  while (performance.now()-start < seconds*1000) {
    await sleep(1000);
    const now = performance.now(), rate = (arrived-prior)*1000/(now-last);
    prior = arrived;
    last = now;
    const n = Math.min(30,Math.max(2,Math.ceil(rate/80)));
    // Skip small fluctuations and keep full headroom above 2,100 requests/s.
    const target = rate > 2100 ? 30 : rate < 180 ? 2 : n;
    lowSamples = target < active.length ? lowSamples+1 : 0;
    if (active.length === target || (target < active.length && lowSamples < 2)) continue;
    const before = active.length;
    if (before < target) active = active.concat(await fleet('v2',target-before));
    else await stop(active.splice(target));
    log({event:'resize',measured_rps:Math.round(rate),before,ready:active.length,
      elapsed_ms:Math.round(performance.now()-start)});
  }
}
try {
  log({lab:'loopback HTTP, process per replica',node:process.version});
  active = await fleet('v1',2);
  const traffic = load('deployment',150,8);
  await sleep(500);
  assert(await release('v2'));
  const good = await traffic;
  assert(healthy(good) && good.errors === 0 && good.revisions.v1 && good.revisions.v2);
  // Exercise an actual switch and automatic reversal. Inject errors only in this phase.
  assert.equal(await release('v3',true),false);
  const recovered = await load('recovered',150,3);
  assert(healthy(recovered) && recovered.revisions.v2 === recovered.sent);
  const baseline = await load('baseline',150,5);
  const [peak] = await Promise.all([load('peak',2250,20),scaleFor(18)]);
  assert.equal(active.length,30);
  const [low] = await Promise.all([load('back-to-baseline',150,6),scaleFor(4)]);
  assert.equal(active.length,2);
  for (const m of [baseline,peak,low]) {
    assert(healthy(m) && m.errors === 0 && m.completed_rps >= .99*m.rps);
  }
  log({result:'PASS'});
} finally {
  edge.close();
  for (const child of children) child.kill('SIGTERM');
}
