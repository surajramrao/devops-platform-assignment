"""Short constant-rate burst with actual 60 s in-flight jobs and ID reconciliation."""
import concurrent.futures
import json
import subprocess
import time

from drain import COMMIT, main


def combined(r):
    def work():
        job = r.lmove("pending", "inflight")
        if job is None:
            raise RuntimeError("lost claim")
        time.sleep(60)
        r.eval(COMMIT, 0, job)
        assert r.lrem("inflight", 1, job) == 1

    def feed():
        start = time.monotonic()
        expected = set()
        futures = []
        last = 2
        with concurrent.futures.ThreadPoolExecutor(max_workers=100) as capacity:
            # A finite 18 s slice of the 20,000/h arrival stream. No hour-long claim.
            for i in range(100):
                time.sleep(max(0, start + i * 3600/20000 - time.monotonic()))
                job = "job-" + str(i)
                r.rpush("pending", job)
                expected.add(job)
                if i % 5 == 4:
                    depth = r.llen("pending")
                    desired = min(100, max(2, depth + r.llen("inflight")))
                    for _ in range(depth):
                        futures.append(capacity.submit(work))
                    if desired in (5,30,60,100):
                        print(f"elapsed={time.monotonic()-start:.2f}s queued={depth} slots={desired}", flush=True)
                    last = desired
            duration = time.monotonic() - start
            assert last == 100 and duration < 20
            for future in futures:
                future.result(timeout=75)
        assert r.llen("pending") == 0 and r.llen("inflight") == 0
        assert r.smembers("receipts") == expected and int(r.get("effects")) == 100
        print(f"accepted=100 job_seconds=60 unique_effects=100 pending=0 inflight=0 "
              f"elapsed={time.monotonic()-start:.2f}s pool_closed=true")

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as tasks:
        jobs = None
        with subprocess.Popen(["node","lab/http.mjs"], stdout=subprocess.PIPE, text=True) as driver:
            for line in driver.stdout:
                print(line,end="",flush=True)
                if json.loads(line).get("event") == "peak-start":
                    jobs = tasks.submit(feed)
            assert driver.wait(timeout=10) == 0
        assert jobs is not None
        jobs.result(timeout=90)
    print("PASS concurrent HTTP and Redis burst")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions are required")
    main(combined)
