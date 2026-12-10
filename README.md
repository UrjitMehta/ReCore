# ReCore

**Dynamic CPU borrowing between virtual machines**

ReCore schedules CPU cores across several virtual machines. When one user needs more than their share, ReCore
borrows idle cores from other users, gives each lender a replacement from a reserve pool, and returns everything
when the job ends. It runs on real VirtualBox VMs and is compared against a FIFO (first-in, first-out) baseline.

ReCore does not create CPU capacity. It reallocates a fixed budget of **16 cores**.

## Contents

- [How it works](#how-it-works)
- [Architecture](#architecture)
- [Requirements](#requirements)
- [Setup](#setup)
- [Running the project](#running-the-project)
- [Dry run test results](#dry-run-test-results)
- [Directory structure](#directory-structure)
- [Known limitations](#known-limitations)
- [Team](#team)
- [License](#license)

## How it works

| | FIFO (baseline) | ReCore |
|---|---|---|
| Cores per user | 2, fixed | 1, plus a shared 8-core reserve pool |
| Order of jobs | strictly as submitted | a job that cannot start yet is skipped and retried |
| Borrowing | never | from other users, when needed |

**A job gets all the cores it asks for, or it waits.** ReCore looks for them in this order:

1. the user's own free cores;
2. free host cores, including cores that running jobs hold but are measured not to be using
   (2 are always kept back for sudden demand);
3. idle cores of other users. Each lender receives the same number from the reserve pool.

Rules that always apply:

- Because of step 2, the number of cores **promised** can exceed 16.
- Replacement cores from the reserve cannot be lent onward.
- A user can hold at most 8 cores, the vCPU maximum of a VM.
- A VM that has stopped sending heartbeats cannot lend.

## Architecture

```
Windows host        ReCore server: job queue, scheduler, core accounting, vCPU hot-plug
     │              192.168.56.1:8000
Root VM             forwards messages and records them; makes no decisions
     │              192.168.56.111:8001
User1 … User8 VMs   submit jobs, run them, report CPU use
                    192.168.56.101 – 108
```

**Life of a job**

1. A User VM submits a job to the Root VM, which forwards it to the server.
2. The server schedules it and records any loans.
3. The User VM asks for its job. The server adds vCPUs to that VM through VirtualBox.
4. Once the VM reports the expected number of CPUs, it receives the job and runs it.
5. The VM reports the result. The server releases the cores and removes the extra vCPUs.

A User VM always starts the conversation. Adding and removing vCPUs is a separate path: the server asks
VirtualBox directly (`VBoxManage`), not through the Root VM.

## Requirements

| Item | Requirement |
|---|---|
| Host | Windows, with VirtualBox 7.2 in its default location |
| Python (host) | 3.12 |
| Network | VirtualBox host-only network, host address `192.168.56.1` |
| Virtual machines | nine Ubuntu VMs named exactly `Root` and `User1` … `User8` |
| VM adapters | one NAT adapter and one host-only adapter each |

## Setup

### 1. Prepare the host

From the project folder:

```powershell
python -m venv myenv312
.\myenv312\Scripts\pip install -r requirements.txt
```

The environment must be named `myenv312`.

### 2. Configure the VMs

Run these on the host while the VMs are **powered off**.

Enable CPU hot-plug (User VMs only):

```powershell
VBoxManage modifyvm User1 --cpus 8 --cpu-hotplug on
```

Share the project folder, read-only (all nine VMs):

```powershell
VBoxManage sharedfolder add User1 --name ReCore --hostpath "<path to this folder>" `
    --readonly --automount --auto-mount-point /mnt/recore
```

### 3. Prepare inside each VM

1. Give the VMs static host-only addresses: Root `192.168.56.111`, User1–User8 `192.168.56.101`–`108`.
2. Install VirtualBox **Guest Additions** matching your VirtualBox version.
3. Allow access to the shared folder, then restart:
   ```bash
   sudo usermod -aG vboxsf $USER
   ```
4. Install the Python packages:
   - **User VMs:** `requests` and `psutil`
   - **Root VM:** `requests`, `fastapi` and `uvicorn`, in a virtual environment at `~/recore-root-venv`

The VM user accounts are expected to be `rootvm` and `user1` … `user8`.

### 4. Store the VM passwords

The app controls the VMs with `VBoxManage guestcontrol`. Create one file per account in
`%USERPROFILE%\recore-secrets\`, containing only that account's password:

```
rootvm.txt, user1.txt, user2.txt, ... user8.txt
```

Keep this folder **outside the project** and never commit it.

## Running the project

1. **Start the web app** from the project folder, and keep the window open:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\run_gui.ps1
   ```
2. **Open** <http://localhost:8501>. The app is reachable only from the host.
3. **Run experiment:** check the four status boxes. Use the buttons there to start missing VMs or the Root service.
4. **Start run.** The app restarts the server, starts an agent in every User VM, and runs the same jobs under FIFO
   and then under ReCore. This takes about 18 minutes.
5. **Live monitor:** follow requests from the User VMs through Root to the server, and watch each core being used,
   borrowed, reused or waited for.
6. **Results:** compare the two schedulers and replay the core map.
7. **Report:** download a self-contained HTML report. Print it from the browser to save a PDF.

**The workload:** all 8 users submit 3 training jobs each. Every job asks for 2 cores and computes on 1.

**VM terminals (optional).** With *Show every VM's terminal on screen* ticked, each VM displays its requests live,
with the VM windows on the left and the app on the right. Log in to all nine VM desktops first (Ubuntu with the
`ptyxis` terminal). The terminals add a little load, so untick the option when measuring.

The experiment can also be run without the app:

```powershell
.\myenv312\Scripts\python.exe -m scripts.run_experiment overask-all
```

## Dry run test results

The dry run exercises the real scheduler code **without any VMs**. It checks the core accounting only; nothing is
executed, resized or timed.

```powershell
.\myenv312\Scripts\python.exe -m scripts.dry_run
```

### Trace 1: borrowing and returning cores (ReCore)

8 users with 1 core each, and an 8-core reserve.

| Step | Event | Outcome | Reserve free | Active loans |
|---|---|---|---|---|
| 1 | User1 asks 2 cores (job A) | A starts: 1 own + 1 from User2 | 7 / 8 | 1 |
| 2 | User3 asks 4 cores (job B) | B starts: 1 own + 3 from User4, User5, User6 | 4 / 8 | 4 |
| 3 | User5 asks 8 cores (job C) | C waits: not enough cores | 4 / 8 | 4 |
| 4 | Job A finishes | C still waits | 5 / 8 | 3 |
| 5 | Job B finishes | C starts: 1 own + 7 borrowed | 1 / 8 | 7 |
| 6 | Job C finishes | everything returned | 8 / 8 | 0 |

### Trace 2: the same requests under FIFO

2 fixed cores per user.

| Request | Outcome |
|---|---|
| User1 asks 2 cores | starts on its own 2 cores |
| User3 asks 4 cores | refused: FIFO can never give one user more than 2 |
| User5 asks 8 cores | refused for the same reason |

### Trace 3: reusing idle cores (ReCore)

Eight jobs each hold 2 cores but use only 1.

| Moment | Ninth job (asks 2 cores) | Cores promised |
|---|---|---|
| Before usage is reported | waits | 16 |
| After usage is reported | starts on 2 reused idle cores | 18 |

### Checks

| Check | Result |
|---|---|
| A job gets its complete request or waits | PASS |
| Without reuse, cores promised stay within the 16-core budget | PASS |
| A waiting job starts once cores are released | PASS |
| All loans and reserve cores are returned | PASS |
| FIFO keeps strict order and never borrows | PASS |
| A VM that is switched off cannot lend | PASS |

**6 of 6 checks passed.**

## Directory structure

```
ReCore/
├── common/                      shared by the server, Root VM and User VMs
│   ├── models.py                job requests and resource reports
│   ├── protocol.py              message format
│   └── transport.py             HTTP client
├── server/                      runs on the Windows host
│   ├── main.py                  API server and coordination
│   ├── job_manager.py           job lifecycle and queue
│   ├── virtualbox_manager.py    adds and removes vCPUs
│   ├── resources/
│   │   ├── resource_manager.py  core accounting for every VM
│   │   ├── lending_manager.py   loans between VMs
│   │   └── reserve_pool.py      the reserve pool
│   └── scheduler/
│       ├── base.py              common scheduler interface
│       ├── fifo.py              FIFO baseline
│       └── recore.py            ReCore scheduler
├── nodes/
│   ├── root/root_node.py        Root VM forwarder
│   └── user/
│       ├── agent.py             long-running agent in each User VM
│       ├── client.py            talks to the server through Root
│       └── executor.py          runs jobs as processes
├── scripts/
│   ├── run_experiment.py        runs FIFO and ReCore on the VMs
│   ├── workload_client.py       submits a VM's jobs on schedule
│   ├── train.py                 the training job (small neural network)
│   ├── submit_job.py            submits a single job by hand
│   ├── dry_run.py               scheduler walkthrough and checks, no VMs
│   └── vm_view.sh               live view shown in a VM terminal
├── config/workloads/            job list for the experiment
├── metrics/
│   ├── scenarios.py             scenario and scheduler settings
│   ├── compute.py               metrics from job records
│   └── report.py                HTML report
├── gui/
│   ├── app.py                   Streamlit web app
│   ├── backend.py               actions the app performs
│   ├── charts.py                result charts
│   ├── coremap.py               core-by-core picture
│   ├── topology.py              host, Root and User VM request diagram
│   └── screen.py                VM terminals and window layout
├── run_gui.ps1                  starts the web app
├── requirements.txt             host Python packages
└── LICENSE
```

Experiment results are written to `results/` when you run the project. That folder is not part of the repository.

## Known limitations

- ReCore is not faster in every case. In testing, when all users were busy and jobs used every core they asked
  for, FIFO performed better.
- Reusing idle cores assumes jobs do not suddenly start using everything they hold. Such spikes are untested.
- VirtualBox CPU hot-plug occasionally leaves a CPU offline or stuck. The server works around it, but a VM may
  need to be powered off and its extra CPUs detached.
- Cancelling a run does not stop training jobs already running in the VMs; allow them a few minutes to finish.
- Server state is held in memory and is lost on restart.
- The accounting supports chained lending (A → B → C), but the scheduler does not create such chains.
- There is no authentication between components, and submitted commands run in a shell. Use only on an isolated
  host-only network.

## Team

- Urjit Mehta
- Sudharshan Mothukuru
- Kashyap Shah

## License

MIT. See [LICENSE](LICENSE).
