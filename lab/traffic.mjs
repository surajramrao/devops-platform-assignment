// New TCP connections expose rolling changes. Use keep-alive for the separate peak test.
import http from 'node:http';
import {setTimeout as delay} from 'node:timers/promises';
const peak = process.argv[2] === 'peak';
const agent = peak ? new http.Agent({keepAlive:true,maxSockets:48}) : false;
const rate = peak ? 2250 : 150, start = performance.now();
let sent = 0, total = 0, errors = 0, times = [], window = {}, counts = {};
function request(due) {
  let complete = false;
  const finish = (rev, ok) => {
    if (complete) return;
    complete = true;
    window[rev] = (window[rev] || 0) + 1;
    counts[rev] = (counts[rev] || 0) + 1;
    times.push(performance.now() - due);
    total++;
    if (!ok) errors++;
  };
  const req = http.get({host:'api',port:8080,agent},res=>{
    res.resume();
    res.on('end',()=>finish(res.headers['x-revision'],res.statusCode===200));
    res.on('error',()=>finish('read-error',false));
  });
  req.on('error',()=>finish('connection-error',false));
  req.setTimeout(1500,()=>req.destroy());
}
if (!peak) setInterval(()=>{
  times.sort((a,b)=>a-b);
  console.log(JSON.stringify({seconds:Math.round((performance.now()-start)/1000),
    total, errors, counts, window, p95_ms:times[Math.ceil(times.length*.95)-1] ?? null}));
  times=[]; window={};
},1000);
while (peak ? sent < rate*20 : performance.now()-start < 300000) {
  const due = start + sent*1000/rate;
  if (due > performance.now()) await delay(due-performance.now());
  request(due);
  sent++;
}
if (peak) {
  while (total < sent && performance.now()-start < 25000) await delay(1);
  const seconds = (performance.now()-start)/1000;
  times.sort((a,b)=>a-b);
  console.log(JSON.stringify({seconds,total,errors,counts,rps:Math.round(total/seconds),
    p95_ms:times[Math.ceil(times.length*.95)-1] ?? null}));
  agent.destroy();
} else process.exit(0);
