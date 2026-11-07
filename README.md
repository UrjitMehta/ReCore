# ReCore

> **Status:** work in progress. This README is a base draft and will be updated as the project develops.

**Dynamic Resource Borrowing for Adaptive High-Performance Computing**

ReCore lets a running job temporarily lend its underutilized CPU cores to a waiting job. A reserved buffer pool of cores replenishes the lender, so it keeps full capacity if its demand spikes. When the borrower finishes, the cores go back to the lender, and the lender returns the buffer cores to the pool.

The system is a virtual HPC simulation using an IaaS-inspired client–server design. It compares ReCore against First-Come, First-Served (FCFS) on resource utilization, waiting time, completion time, throughput and performance degradation.

## Architecture

| Tier | Machine | Role |
|---|---|---|
| Server | 1 Windows machine (192.168.56.1) | Job submission, metrics, GUI |
| Root | 1 Ubuntu VM (192.168.56.111) | Cross-rack coordination |
| Parent | 2 Ubuntu VMs (192.168.56.109, .110) | Rack-Cluster-inspired policy: parent 1 runs ReCore, parent 2 runs FCFS |
| User | 8 Ubuntu VMs (192.168.56.101-108) | Users 1-4 under ReCore, users 5-8 under FCFS |

Both groups of users get identical workloads so the results are comparable.

## Project Structure

```
ReCore/
├── README.md
├── LICENSE
├── requirements.txt
├── docs/          # problem statement, architecture, rules, network setup
├── config/        # topology, ReCore and FCFS settings, workload traces
├── common/        # shared message protocol, models, transport, logging
├── server/        # Windows server: job manager, metrics collector
├── nodes/
│   ├── root/      # root VM: cross-rack coordinator
│   ├── parent/    # parent VMs: ReCore policy and FCFS policy
│   └── user/      # user VMs: client and simulated job executor
├── simulation/    # workload generator, utilization model
├── gui/           # dashboard
├── metrics/       # metric computation and plots
├── scripts/       # VM setup, connectivity checks, experiment runner
├── tests/         # unit tests for both policies
└── results/       # final summaries and plots
```

## Branches

- `main`: stable
- `dev`: integration branch, where pull requests go
- feature branches, for example `structure/sudha-structure`: one per task, merged into `dev`

## Team

- Sudharshan Mothukuru
- Urjit Mehta
