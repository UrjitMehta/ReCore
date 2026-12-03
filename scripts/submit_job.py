"""
Submit one job for a User VM. Its agent (nodes.user.agent) executes it.

Run inside that VM:

    python3 -B -m scripts.submit_job --vm-id User2 --vcpus 2 "sleep 10; nproc"
"""

import argparse
from uuid import uuid4

from common.models import JobRequest
from nodes.user.client import UserVMClient


def main():
    parser = argparse.ArgumentParser(description="Submit a ReCore job")
    parser.add_argument("command", help="Shell command to run")
    parser.add_argument("--vm-id", required=True)
    parser.add_argument("--vcpus", type=int, default=1)
    parser.add_argument("--root-url", default="http://192.168.56.111:8001")
    args = parser.parse_args()

    request = JobRequest(
        job_id=f"{args.vm_id}-{uuid4().hex[:8]}",
        user_vm_id=args.vm_id,
        command=args.command,
        requested_vcpus=args.vcpus,
    )

    with UserVMClient(vm_id=args.vm_id, root_url=args.root_url, timeout=60) as client:
        print(client.submit_job(request))


if __name__ == "__main__":
    main()
