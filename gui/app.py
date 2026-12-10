"""
ReCore web console.

    myenv312\\Scripts\\python.exe -m streamlit run gui/app.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import streamlit as st

from gui import backend, charts, coremap, screen, topology
from metrics.compute import change_percent, comparability, job_rows
from metrics.report import METRICS, build_report, headline
from metrics.scenarios import BUDGET, JOB_ASKS, JOB_USES, POLICIES, POLICY_RULES, SCENARIOS

st.set_page_config(page_title="ReCore Console", page_icon=":material/memory:", layout="wide")
st.markdown("""<style>
 .block-container {padding-top: 2.2rem; max-width: 1200px;}
 [data-testid="stMetric"] {border: 1px solid rgba(128,128,128,.25); border-radius: 10px; padding: 12px 14px;}
</style>""", unsafe_allow_html=True)


def completed_runs(scenario: str) -> list[tuple[dict, dict]]:
    found = []
    for run in backend.list_runs():
        results = backend.results_of(run)
        if run["scenario"] == scenario and run["state"] == "completed" and "FIFO" in results and "ReCore" in results:
            found.append((run, results))
    return found


def run_label(run: dict) -> str:
    return f"{(run.get('started') or '').replace('T', '  ')}  ({', '.join(run['policies'])})"


# What to expect from each scenario, in plain words.
WHY = {
    "overask-all": "Everyone is busy, but half of each job's cores sit unused. FIFO cannot touch them; "
                   "ReCore can give them to waiting jobs.",
}

# ------------------------------------------------------------------ results

def core_replay(scenario: str, results: dict):
    """Both schedulers side by side at the same moment of their runs."""

    st.subheader("Core map replay")
    st.caption("Move the slider, or press Play, to watch cores being taken, lent and freed.")
    end = int(max((row["finished (s)"] or 0) for data in results.values() for row in job_rows(data["jobs"]))) + 1
    key = f"moment-{scenario}"
    left, right = st.columns([5, 1], vertical_alignment="bottom")
    moment = left.slider("Seconds since the first request", 0, end, min(40, end), key=key)
    play = right.button("Play", key=f"play-{scenario}", width="stretch")

    st.html(coremap.STYLE + coremap.LEGEND)
    frames = [column.empty() for column in st.columns(len(results))]

    def draw(seconds):
        for frame, (policy, data) in zip(frames, results.items()):
            state = coremap.at_time(policy, data["jobs"], seconds)
            busy, waiting = coremap.counts(state)
            title = f"{policy} at {seconds} s: {busy} cores busy, {waiting} waiting"
            frame.html(coremap.render(state, title))

    if play:
        for seconds in range(0, end + 4, 4):
            draw(min(seconds, end))
            time.sleep(0.25)
    else:
        draw(moment)


def verdict(results: dict) -> str:
    """One plain sentence on who did better, from the measured numbers."""

    base, recore = results["FIFO"]["summary"], results["ReCore"]["summary"]
    total = change_percent(base.get("makespan (s)"), recore.get("makespan (s)"))
    wait = change_percent(base.get("avg waiting time (s)"), recore.get("avg waiting time (s)"))
    if total is None or wait is None:
        return "Not enough data for a verdict."
    if total <= -5 or wait <= -10:
        return (f"**ReCore did better in this run:** all jobs finished {abs(total):.0f}% "
                f"{'sooner' if total < 0 else 'later'} and jobs waited {abs(wait):.0f}% "
                f"{'less' if wait < 0 else 'more'} than under FIFO.")
    if total >= 5 or wait >= 10:
        return (f"**FIFO did better in this run:** ReCore took {total:+.0f}% total time and "
                f"{wait:+.0f}% waiting time compared with FIFO.")
    return (f"**About the same in this run:** total time differs by {total:+.0f}% and waiting time by "
            f"{wait:+.0f}%, too little to call either one better.")


def scenario_results(scenario: str):
    st.markdown(f"**The situation:** {SCENARIOS[scenario]['summary']}")
    st.caption(WHY[scenario])
    runs = completed_runs(scenario)
    if not runs:
        st.info("No completed run yet. Start one on the **Run experiment** page.")
        return

    index = st.selectbox("Run", range(len(runs)), format_func=lambda i: run_label(runs[i][0]), key=f"run-{scenario}")
    run, results = runs[index]

    st.markdown(verdict(results))
    comparable, note = comparability(results)
    (st.success if comparable else st.error)(
        ("Fair comparison. " if comparable else "Not a fair comparison. ") + note,
        icon=":material/check_circle:" if comparable else ":material/warning:")

    base, recore = results["FIFO"]["summary"], results["ReCore"]["summary"]
    tiles = [("All jobs finished", "makespan (s)", "s", True), ("Average wait", "avg waiting time (s)", "s", True),
             ("Average turnaround", "avg turnaround time (s)", "s", True),
             ("Jobs per minute", "throughput (jobs/min)", "", False)]
    for column, (label, key, unit, lower) in zip(st.columns(4), tiles):
        change = change_percent(base.get(key), recore.get(key))
        column.metric(f"ReCore: {label}", f"{recore.get(key)} {unit}".strip(),
                      None if change is None else f"{change:+.1f}% vs FIFO {base.get(key)}",
                      delta_color="inverse" if lower else "normal")

    for line in headline(results):
        st.markdown(f"- {line}")

    core_replay(scenario, results)

    st.subheader("Time comparison")
    st.caption("Lower is better.")
    st.plotly_chart(charts.time_metrics(results), width="stretch", key=f"bars-{scenario}")

    st.subheader("Job timeline")
    st.caption("Grey: waiting. Colour: running. Hover a bar to see which users lent cores.")
    st.plotly_chart(charts.timeline(results), width="stretch", key=f"line-{scenario}")

    table, jobs, terminals = st.tabs(["All metrics", "Job table", "VM terminals"])
    with table:
        st.dataframe(pd.DataFrame(
            [{"Metric": label, **{p: d["summary"].get(key) for p, d in results.items()}} for label, key, _ in METRICS]),
            hide_index=True, width="stretch")
    with jobs:
        policy = st.radio("Scheduler", list(results), horizontal=True, key=f"jobs-{scenario}")
        frame = pd.DataFrame(job_rows(results[policy]["jobs"]))
        st.dataframe(frame, hide_index=True, width="stretch")
        st.download_button("Download this table (CSV)", frame.to_csv(index=False),
                           f"{run['id']}-{policy}.csv", "text/csv", key=f"csv-{scenario}")
    with terminals:
        left, right = st.columns(2)
        policy = left.selectbox("Scheduler", list(results), key=f"term-policy-{scenario}")
        vm = right.selectbox("User VM", [f"User{n}" for n in range(1, 9)], key=f"term-vm-{scenario}")
        text = backend.log_of(run, policy, vm)
        if text:
            st.code(text, language="log", height=420)
        else:
            st.info("No terminal log was saved for this run.")


def page_results():
    st.title("Results")
    st.markdown("Finished runs measured on the VMs. Each run gives the **same jobs** to FIFO and then to ReCore.")
    for scenario, info in SCENARIOS.items():
        st.subheader(info["title"])
        scenario_results(scenario)


# ------------------------------------------------------------------ run

def readiness() -> bool:
    state = backend.status()
    users = len(state["vms"] & {f"User{n}" for n in range(1, 9)})
    columns = st.columns(4)
    columns[0].metric("User VMs running", f"{users} / 8")
    columns[1].metric("Root VM", "running" if "Root" in state["vms"] else "off")
    columns[2].metric("Root service", "up" if state["root"] else "down")
    columns[3].metric("Server", state["server"]["scheduler"] if state["server"] else "stopped")

    if state["missing_passwords"]:
        st.error("Missing password files in recore-secrets: " + ", ".join(state["missing_passwords"]))

    left, right = st.columns(2)
    if users < 8 or "Root" not in state["vms"]:
        if left.button("Start the missing VMs", width="stretch"):
            with st.spinner("Starting VMs (allow a minute for them to boot)..."):
                st.toast("Started: " + (", ".join(backend.start_vms()) or "none"))
            st.rerun()
    if "Root" in state["vms"] and not state["root"]:
        if right.button("Start the Root service", width="stretch"):
            with st.spinner("Starting the Root service..."):
                st.toast(backend.start_root_service() or "no output")
            st.rerun()

    return users == 8 and state["root"] and not state["missing_passwords"]


def page_run():
    st.title("Run experiment")
    st.markdown("Set up a comparison here. When you press **Start run** you are taken to the "
                "**Live monitor**, where you can watch it.")

    if backend.active_run():
        st.info("A run is already in progress.")
        if st.button("Open the Live monitor", type="primary"):
            st.switch_page(PAGES["live"])
        return

    st.subheader("1. Is everything ready?")
    ready = readiness()

    st.subheader("2. What will run")
    scenario = next(iter(SCENARIOS))
    st.markdown(f"**{SCENARIOS[scenario]['title']}.** {SCENARIOS[scenario]['summary']}")
    st.caption(WHY[scenario])
    st.markdown("\n".join(f"- **{name}**: {POLICY_RULES[name]}" for name in POLICIES))

    show_vms = st.checkbox("Show every VM's terminal on screen (demonstration)", value=True,
                           help="VM windows go on the left half of the screen and this app on the right.")
    if show_vms:
        st.caption("Each VM must be logged in to its desktop. The terminals add a little load, so use a run "
                   "with this unticked for numbers you quote.")

    st.subheader("3. Start")
    minutes = SCENARIOS[scenario]["minutes"]
    st.markdown(f"Takes about **{minutes:.0f} minutes**. The app restarts the server, starts an agent in every "
                "User VM, and each VM submits its own jobs. Avoid using the VMs, as extra load changes the timings.")
    if st.button("Start run", type="primary", disabled=not ready):
        backend.start_experiment(scenario, show_vms)
        st.session_state["watching"] = True
        st.switch_page(PAGES["live"])
    if not ready:
        st.warning("Start is disabled until all eight User VMs and the Root service are up.")


# ------------------------------------------------------------------ live

def explain_step(message: str) -> str:
    """Say in plain words what the current step of a run is doing."""

    steps = {
        "restarting the server": "The Windows server is restarting with this scheduler's settings. "
                                 "The diagram is empty for a few seconds.",
        "starting an agent": "An agent is being started inside each User VM. It will talk to the server through Root.",
        "waiting for idle VMs": "No jobs yet. The server is removing unused vCPUs until every User VM has 1.",
        "loading its jobs": "Each User VM is reading its own jobs and will submit them at their set times.",
        "jobs finished": "Jobs are running inside the User VMs. Watch requests, cores and the waiting queue below.",
        "terminal log": "All jobs are done. The app is copying each VM's terminal log.",
    }
    return next((text for key, text in steps.items() if key in message), "Preparing.")


def request_view(data):
    traffic = backend.traffic()
    st.subheader("Where requests come from and go")
    st.html(topology.render(data, traffic))

    st.subheader("Latest requests through the Root VM")
    st.caption("Recorded by the Root VM itself, with the address each request came from. "
               "Heartbeats, usage reports and empty polls are not listed.")
    rows = topology.request_log(traffic)
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    elif traffic.get("root") is None:
        st.warning("The Root service does not answer, or is an older version. Restart it.")
    else:
        st.info("No job requests yet.")


def live_panel():
    data = backend.live()
    request_view(data)

    st.subheader("Cores right now")
    if data is None:
        st.info("The server is restarting between schedulers.")
        return

    resources, reports = data["resources"], data["reports"]
    pool = resources["reserve_pool"]
    columns = st.columns(4)
    columns[0].metric("Cores given to jobs", sum(v["reserved_job_cores"] for v in resources["vms"].values()))
    columns[1].metric("Reserve free", f"{pool['available_cores']} / {pool['total_cores']}"
                      if pool["total_cores"] else "none (FIFO)")
    columns[2].metric("Active loans", resources["lending"]["active_loan_count"])
    columns[3].metric("Jobs running", sum(j["status"] == "running" for j in data["jobs"]))

    st.caption(f"Each box is a core given to a user. The budget is {BUDGET}; 'reused idle' boxes are cores "
               "another job reserved but is not using.")
    st.html(coremap.STYLE + coremap.LEGEND)
    st.html(coremap.render(coremap.from_live(resources, data["jobs"])))

    with st.expander("Numbers per VM and the job list"):
        st.dataframe(pd.DataFrame([{
            "VM": name,
            "online": "yes" if vm["online"] else "no",
            "CPUs online": reports.get(name, {}).get("total_vcpus"),
            "given to jobs": vm["reserved_job_cores"],
            "measured busy": vm.get("busy_cores"),
            "borrowed": vm["borrowed_cores"],
            "lent": vm["lent_cores"],
            "reserve replacement": vm["reserve_replacement_cores"],
        } for name, vm in resources["vms"].items()]), hide_index=True, width="stretch")
        if data["jobs"]:
            st.dataframe(pd.DataFrame([{
                "job": j["job_id"], "user": j["user_vm_id"], "cores asked": j["requested_vcpus"],
                "status": j["status"], "error": j["error"]} for j in data["jobs"]]),
                hide_index=True, width="stretch", height=240)


@st.fragment(run_every=3)
def run_monitor():
    run = backend.active_run()
    if run is None:
        st.rerun(scope="app")

    st.subheader(f"Running now: {SCENARIOS[run['scenario']]['title']}")
    message = run.get("message", "")
    st.progress(run.get("progress", 0.0), text=message)
    scheduler = message.split(":")[0]
    if scheduler in POLICY_RULES:
        st.info(f"**Scheduler being measured: {scheduler}.** {POLICY_RULES[scheduler]}  \n"
                f"**What is happening:** {explain_step(message)}")
    if run.get("not_logged_in"):
        st.warning("No terminal could be opened on: " + ", ".join(run["not_logged_in"]) +
                   ". Log in to those VMs, then use **Show VM terminals** after this run.")
    if run.get("demo") and st.button("Arrange windows again"):
        screen.arrange_windows()
    if st.button("Cancel this run", help="Stops the run and tidies up. Its results are not kept."):
        backend.cancel_experiment(run)
        st.toast("Cancelling; the VMs are being tidied up.")
    live_panel()


def check_in_vm():
    with st.expander("Check for yourself inside a User VM"):
        st.markdown("Open a User VM window in VirtualBox, log in, open a terminal and run:")
        st.code("tail -F /tmp/recore-demo.log", language="bash")
        st.markdown("You see that VM submit its jobs (`REQUEST`), get an `ANSWER`, `Started` and `Reported` them. "
                    "In a second terminal, this shows its CPU count changing and the training process:")
        st.code("watch -n 1 'nproc; pgrep -af scripts.train | head -4'", language="bash")
        st.caption("The job names match this page. Using a VM's desktop adds load, so watch one or two VMs only.")


def finished_notice():
    last = next(iter(backend.list_runs()), None)
    if not last:
        return
    text = f"Last run ({SCENARIOS[last['scenario']]['title']}): **{last['state']}**. {last.get('message', '')}"
    (st.success if last["state"] == "completed" else st.warning)(text)
    if last["state"] == "completed" and st.button("See its results", type="primary"):
        st.switch_page(PAGES["results"])


def page_live():
    st.title("Live monitor")
    st.markdown("What the real system is doing at this moment, refreshed every 3 seconds.")

    if backend.active_run():
        check_in_vm()
        run_monitor()
        return

    finished_notice()
    st.info("No run is in progress. Start one on **Run experiment**, or try single jobs below.")
    columns = st.columns(3)
    if columns[0].button("Show VM terminals", width="stretch"):
        with st.spinner("Opening terminals in the VMs..."):
            views = screen.open_vm_views()
            screen.arrange_windows()
        missing = [vm for vm, answer in views.items() if answer == "NOLOGIN"]
        if missing:
            st.warning("Not logged in to the desktop: " + ", ".join(missing))
    if columns[1].button("Arrange windows", width="stretch"):
        screen.arrange_windows()
    if columns[2].button("Close VM terminals", width="stretch"):
        with st.spinner("Closing..."):
            screen.close_vm_views()
    check_in_vm()

    with st.expander("Try it by hand: submit single jobs"):
        st.markdown("First start the agents, then submit from any User VM.")
        left, right = st.columns([2, 1])
        scheduler = left.radio("Scheduler", ["ReCore", "FIFO"], horizontal=True)
        start, stop = right.columns(2)
        if start.button("Start agents", width="stretch"):
            with st.spinner("Restarting the server and starting 8 agents..."):
                backend.start_agents(scheduler)
            st.toast(f"Agents running under {scheduler}")
        if stop.button("Stop agents", width="stretch"):
            with st.spinner("Stopping agents..."):
                backend.stop_all_agents()

        with st.form("submit"):
            columns = st.columns(4)
            user = columns[0].selectbox("User VM", range(1, 9), format_func=lambda n: f"User{n}")
            cores = columns[1].number_input("Cores to ask for", 1, 8, JOB_ASKS)
            uses = columns[2].number_input("Cores it really uses", 1, 8, JOB_USES)
            epochs = columns[3].number_input("Training epochs", 50, 2000, 300, step=50)
            if st.form_submit_button("Submit"):
                with st.spinner(f"User{user} is submitting..."):
                    st.code(backend.submit_training_job(user, cores, min(uses, cores), epochs))

        columns = st.columns([1, 1, 3], vertical_alignment="bottom")
        vm = columns[0].selectbox("VM terminal", range(1, 9), format_func=lambda n: f"User{n}", key="live-vm")
        if columns[1].button("Fetch latest lines"):
            st.session_state["terminal"] = (vm, backend.vm_terminal(vm))
        if "terminal" in st.session_state:
            number, text = st.session_state["terminal"]
            st.code(f"user{number}@user{number}:~$ tail /tmp/recore-demo.log\n{text}", language="log")

    st.fragment(run_every=3)(live_panel)()


# ------------------------------------------------------------------ report

def page_report():
    st.title("Report")
    st.markdown("Choose which run to include for each scenario, then download one file with the method, "
                "rules, results, charts, every job and the limitations.")
    chosen = []
    for scenario, info in SCENARIOS.items():
        runs = completed_runs(scenario)
        if not runs:
            st.caption(f"{info['title']}: no completed run yet.")
            continue
        index = st.selectbox(info["title"], [None] + list(range(len(runs))), index=1,
                             format_func=lambda i: "leave out" if i is None else run_label(runs[i][0]),
                             key=f"report-{scenario}")
        if index is not None:
            chosen.append(runs[index])

    if not chosen:
        return

    report = build_report(chosen)
    st.download_button("Download report (HTML)", report, "recore-report.html", "text/html", type="primary")
    st.caption("Open it in a browser; use Print → Save as PDF for a PDF copy.")
    st.subheader("Summary")
    for run, results in chosen:
        st.markdown(f"**{SCENARIOS[run['scenario']]['title']}**")
        comparable, note = comparability(results)
        if not comparable:
            st.warning(note)
        for line in headline(results):
            st.markdown(f"- {line}")


st.sidebar.title("ReCore")
st.sidebar.caption("CPU lending between virtual machines")
PAGES = {
    "results": st.Page(page_results, title="Results", icon=":material/bar_chart:", default=True),
    "run": st.Page(page_run, title="Run experiment", icon=":material/play_circle:", url_path="run"),
    "live": st.Page(page_live, title="Live monitor", icon=":material/monitor_heart:", url_path="live"),
    "report": st.Page(page_report, title="Report", icon=":material/description:", url_path="report"),
}
st.navigation(list(PAGES.values())).run()
