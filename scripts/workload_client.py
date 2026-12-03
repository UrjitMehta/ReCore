"""
Run inside a User VM: submit this VM's jobs from a workload file at
their scheduled times, printing each request and the server's answer.

    python3 -B -u -m scripts.workload_client --vm-id User1 \
        --workload config/workloads/small.json --run-id fifo-small --start-at EPOCH
"""

import argparse
import json
import time

from common.models import JobRequest
from nodes.user.client import UserVMClient


def say(text):
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Submit one VM's share of a workload")
    parser.add_argument("--vm-id", required=True)
    parser.add_argument("--workload", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--start-at", type=float, default=None, help="Common start time (Unix seconds)")
    parser.add_argument("--root-url", default="http://192.168.56.111:8001")
    args = parser.parse_args()

    with open(args.workload, encoding="utf-8") as file:
        jobs = [job for job in json.load(file)["jobs"] if job["vm"] == args.vm_id]

    start = args.start_at or time.time()
    say(f"{args.vm_id} has {len(jobs)} job(s) to request in run {args.run_id}")

    with UserVMClient(vm_id=args.vm_id, root_url=args.root_url, timeout=60) as client:
        for job in sorted(jobs, key=lambda item: item["offset"]):
            time.sleep(max(0.0, start + job["offset"] - time.time()))

            request = JobRequest(
                job_id=f"{args.run_id}-{job['id']}",
                user_vm_id=args.vm_id,
                command=job["command"].format(**job),
                requested_vcpus=job["vcpus"],
            )
            what = job.get("label", "job")
            say(f"REQUEST  {job['id']}: {job['vcpus']} vCPU(s), {what}")

            try:
                reply = client.submit_job(request)
                say(f"ANSWER   {job['id']}: {reply['job_status'].upper()} ({reply['scheduler']})")
            except Exception as exc:
                say(f"REFUSED  {job['id']}: {str(exc).splitlines()[-1][-60:]}")


if __name__ == "__main__":
    main()
