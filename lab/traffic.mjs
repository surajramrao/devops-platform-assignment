// Run inside a lab-only Pod. New TCP connections observe Service endpoint changes.
import http from 'node:http';
import {setTimeout as wait} from 'node:timers/promises';
const [host,seconds,rate] = process.argv.slice(2);
const start = performance.now(), times = [], counts = {}, tasks = [];
let errors = 0;
function request(due) {
  return new Promise(resolve => {
    let finished = false;
    function done(rev, ok) {
      if (finished) return;
      finished = true;
      counts[rev] = (counts[rev] || 0) + 1;
      times.push(performance.now() - due);
      if (!ok) errors++;
      resolve();
    }
    const req = http.get({host,port:8080,agent:false},res=>{
      res.resume();
      res.on('end',()=>done(res.headers['x-revision'],res.statusCode===200));
      res.on('error',()=>done('read-error',false));
    });
    req.on('error',()=>done('connection-error',false));
    req.setTimeout(1500,()=>req.destroy());
  });
}
for (let i=0; i<seconds*rate; i++) {
  const due = start + 1000*i/rate;
  if (due>performance.now()) await wait(due-performance.now());
  tasks.push(request(due));
}
await Promise.all(tasks);
times.sort((a,b)=>a-b);
console.log(JSON.stringify({counts, sent:times.length, errors, p95_ms:times[Math.ceil(times.length*.95)-1]}));
