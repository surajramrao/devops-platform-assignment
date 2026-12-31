"""Disposable Redis drill. No production queue names, endpoints or credentials."""
import concurrent.futures
import datetime
import math
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import tempfile
import threading
import time

import redis

# This transaction stands in for a unique job receipt and a side effect in one DB transaction.
COMMIT = """
if redis.call('SADD','receipts',ARGV[1]) == 1 then
   redis.call('INCR','effects')
else
   redis.call('INCR','duplicate_attempts')
end
"""
def consume(r, quit_event):
    while not quit_event.is_set():
        job = r.lmove('pending', 'inflight')
        if job is None:
            quit_event.wait(.05)
            continue
        time.sleep(.08)
        r.eval(COMMIT, 0, job)
        assert r.lrem('inflight', 1, job) == 1

def drill(r):
    print(datetime.datetime.now(datetime.timezone.utc).isoformat(), "Redis", r.info()['redis_version'])
    expected = {str(i) for i in range(900)}
    r.rpush('pending', *sorted(expected))
    claimed = r.lmove('pending', 'inflight')
    r.eval(COMMIT, 0, claimed)
    # Simulate a crash between commit and ack. No other consumers yet, so ownership is known.
    assert r.lmove('inflight', 'pending') == claimed
    print('injected unacked commit and requeued job', claimed)
    max_seen = 0
    start = time.monotonic()
    active, futures = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=30) as pool:
        def scale(n):
            for _ in range(n - len(active)):
                stop = threading.Event()
                active.append(stop)
                futures.append(pool.submit(consume, r, stop))
            while len(active) > n:
                active.pop().set()  # No new claim. Finish the current job before exit.
        try:
            scale(2)
            while True:
                depth = r.llen('pending')
                desired = min(30, max(2, math.ceil(depth/30)))
                if desired != len(active):
                    print(f"elapsed={time.monotonic()-start:.2f}s depth={depth} consumers={len(active)}->{desired}")
                    scale(desired)
                max_seen = max(max_seen, len(active))
                if depth == 0 and r.llen('inflight') == 0:
                    break
                assert time.monotonic()-start < 90
                time.sleep(.25)
        finally:
            scale(0)
    for x in futures:
        x.result()
    assert max_seen == 30 and r.smembers('receipts') == expected
    assert int(r.get('effects')) == 900 and r.get('duplicate_attempts') == '1'
    print('PASS accepted=900 unique_effects=900 duplicates_suppressed=1 pending=0 inflight=0')
    print('Testing SIGTERM on a real 60-second job', flush=True)
    r.rpush('pending','long','next')
    pid = os.fork()
    if pid == 0:
        try:
            stopping = threading.Event()
            signal.signal(signal.SIGTERM, lambda *args: stopping.set())
            job = r.lmove('pending','inflight')
            assert job == 'long'
            time.sleep(60)
            r.eval(COMMIT, 0, job)
            assert r.lrem('inflight', 1, job) == 1
            assert stopping.is_set()
        except BaseException:
            os._exit(1)
        os._exit(0)
    start = time.monotonic()
    try:
        while r.llen('inflight') == 0:
            assert time.monotonic()-start < 5
            time.sleep(.05)
        os.kill(pid, signal.SIGTERM)
        _, status = os.waitpid(pid,0)
        pid = None
        assert status == 0 and r.sismember('receipts', 'long')
        assert r.llen('inflight') == 0 and r.lrange('pending',0,-1) == ['next']
        print(f'PASS drain_seconds={time.monotonic()-start:.2f} long_job=ack next_job=unclaimed')
    finally:
        if pid:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)

def main(task=drill):
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = sock.getsockname()[1]
        sock.close()
        key = secrets.token_hex(24)
        config = Path(tmp)/'redis.conf'
        config.write_text(f'port {port}\nbind 127.0.0.1\nrequirepass {key}\nsave ""\n')
        server = subprocess.Popen(['redis-server',str(config)],cwd=tmp,stdout=subprocess.DEVNULL)
        r = redis.Redis(host='127.0.0.1',port=port,password=key,decode_responses=True,socket_timeout=3)
        try:
            for _ in range(100):
                assert server.poll() is None
                try:
                    if r.ping():
                        break
                except redis.ConnectionError:
                    time.sleep(.05)
            task(r)
        finally:
            r.close()
            server.terminate()
            server.wait(timeout=10)

if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions are required')
    main()
