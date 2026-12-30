// Synthetic HTTP fixture only. No application source or database behaviour is assumed.
import http from 'node:http';
const revision = process.argv[2] || 'v1';
let count = 0, failed = false;
const server = http.createServer((req, res) => {
  if (req.url === '/healthz' || req.url === '/readyz') return res.end('ok');
  if (req.url === '/metrics') return res.end('fixture_requests_total ' + count + '\n');
  if (process.send && req.url === '/inject-fault') failed = true;
  count++;
  res.setHeader('x-revision', revision);
  res.statusCode = failed || revision === 'bad' ? 503 : 200;
  res.end(revision);
});
server.listen(process.send ? 0 : 8080, process.send ? '127.0.0.1' : '0.0.0.0', () => {
  process.send?.(server.address().port);
});
const drain = () => server.close(() => process.exit(0));
process.on('SIGTERM', drain);
process.on('disconnect', drain);
