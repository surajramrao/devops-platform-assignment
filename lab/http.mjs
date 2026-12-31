// Constant-arrival HTTP driver, round robin and control loop. Targets are always loopback.
import assert from 'node:assert/strict';
import { fork } from 'node:child_process';
import { once } from 'node:events';
import http from 'node:http';
import { setTimeout as sleep } from 'node:timers/promises';

const log = data => console.log(JSON.stringify({utc:new Date().toISOString(), ...data}));
const children = new Set();
// Queue above this limit in the driver. Time spent waiting counts toward latency.
const connections = new http.Agent({keepAlive:true, maxSockets:32, maxFreeSockets:16});
function get(port, path = '/') {
  return new Promise(resolve => {
    const req = http.get({host:'127.0.0.1', port, path, agent:connections}, res => {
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
// Client-side round robin keeps a second HTTP proxy out of the measurement.
let active = [], cursor = 0, arrivals = 0;
const fleet = (revision,n) => Promise.all(Array.from({length:n}, () => boot(revision)));
async function load(phase, rps, seconds) {
  const start = performance.now(), latency = [], revisions = {}, pending = [];
  let errors = 0, sent = 0, maxLag = 0;
  const count = rps*seconds;
  while (sent < count) {
    const elapsed = performance.now()-start;
    while (sent < count && sent*1000/rps <= elapsed) {
      const due = start + sent*1000/rps;
      maxLag = Math.max(maxLag,performance.now()-due);
      sent++;
      arrivals++;
      pending.push(get(active[cursor++ % active.length].port).then(([status,rev]) => {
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
async function scaleFor(seconds) {
  const start = performance.now();
  let last = start, prior = arrivals, lowSamples = 0;
  while (performance.now()-start < seconds*1000) {
    await sleep(1000);
    const arrived = arrivals;
    const now = performance.now(), rate = (arrived-prior)*1000/(now-last);
    prior = arrived;
    last = now;
    const n = Math.min(30,Math.max(2,Math.ceil(rate/80)));
    // Skip small fluctuations and keep full headroom above 2,100 requests/s.
    const target = rate > 2100 ? 30 : rate < 180 ? 2 : n;
    lowSamples = target < active.length ? lowSamples+1 : 0;
    if (active.length === target || (target < active.length && lowSamples < 2)) continue;
    const before = active.length;
    if (before < target) {
      // Stagger child startup so a burst of forks cannot starve the driver.
      while (active.length < target) {
        const additions = await fleet('v2',Math.min(4,target-active.length));
        active.push(...additions);
      }
    }
    else {
      const retiring = active.splice(target);
      await sleep(100);
      await stop(retiring);
    }
    log({event:'resize',measured_rps:Math.round(rate),before,ready:active.length,
      elapsed_ms:Math.round(performance.now()-start)});
  }
}
try {
  log({lab:'direct loopback HTTP, process per replica',node:process.version});
  active = await fleet('v2',2);
  const baseline = await load('baseline',150,5);
  log({event:'peak-start'});
  const [peak] = await Promise.all([load('peak',2250,20),scaleFor(18)]);
  assert.equal(active.length,30);
  const [low] = await Promise.all([load('back-to-baseline',150,6),scaleFor(4)]);
  assert.equal(active.length,2);
  for (const m of [baseline,peak,low]) {
    assert(healthy(m) && m.errors === 0 && m.completed_rps >= .99*m.rps);
  }
  log({result:'PASS'});
} finally {
  connections.destroy();
  for (const child of children) child.kill('SIGTERM');
}
