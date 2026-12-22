"""Helper process for the fault-injection test: claims a render job, starts
working on it (heartbeating), then hangs until the test SIGKILLs it."""
import os
import sys
import time

sys.path.insert(0, os.getcwd())

from modules.backend.src.workers import render_queue as rq  # noqa: E402


class HangingRunner:
    def tts(self, segment):
        print("STARTED", flush=True)
        time.sleep(600)  # killed long before this returns


if __name__ == "__main__":
    job_id = rq.claim("doomed", lease_sec=int(sys.argv[1]))
    print(f"CLAIMED {job_id}", flush=True)
    rq.execute(job_id, "doomed", HangingRunner(), lease_sec=int(sys.argv[1]))
