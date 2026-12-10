"""
Plotly charts. Each scheduler keeps the same colour everywhere.
"""

import plotly.graph_objects as go
from plotly.subplots import make_subplots

from metrics.compute import job_rows

COLORS = {"FIFO": "#f47230", "ReCore": "#257de0"}
WAITING = "rgba(128,128,128,0.35)"
GRID = "rgba(128,128,128,0.18)"


def _style(figure, height):
    figure.update_layout(
        height=height, margin=dict(l=10, r=10, t=40, b=10),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, traceorder="normal"),
        bargap=0.3, bargroupgap=0.08,
    )
    figure.update_xaxes(gridcolor=GRID, zeroline=False)
    figure.update_yaxes(gridcolor=GRID, zeroline=False)
    return figure


def time_metrics(results: dict):
    """Seconds only, so all bars share one axis. Lower is better."""

    metrics = [("Average wait", "avg waiting time (s)"), ("Longest wait", "max waiting time (s)"),
               ("Average turnaround", "avg turnaround time (s)"), ("All jobs finished", "makespan (s)")]
    figure = go.Figure()
    for policy, data in results.items():
        values = [data["summary"].get(key) for _, key in metrics]
        figure.add_bar(
            name=policy, x=[label for label, _ in metrics], y=values, marker_color=COLORS[policy],
            text=[f"{v:.0f}" if v is not None else "" for v in values], textposition="outside",
            hovertemplate="%{x}: %{y:.1f} s<extra>" + policy + "</extra>")
    figure.update_layout(barmode="group", barcornerradius=4)
    figure.update_yaxes(title_text="seconds", rangemode="tozero")
    return _style(figure, 380)


def timeline(results: dict):
    """One panel per scheduler: grey while a job waits, coloured while it runs."""

    names = list(results)
    rows = {name: job_rows(results[name]["jobs"]) for name in names}
    figure = make_subplots(rows=len(names), cols=1, shared_xaxes=True, vertical_spacing=0.08,
                           subplot_titles=names)

    for index, name in enumerate(names, start=1):
        jobs = sorted(rows[name], key=lambda r: (r["user"], r["queued (s)"]))
        jobs = [j for j in jobs if j["started (s)"] is not None and j["finished (s)"] is not None]
        labels = [j["job"] for j in jobs]
        figure.add_bar(row=index, col=1, orientation="h", y=labels, base=[j["queued (s)"] for j in jobs],
                       x=[j["waited (s)"] for j in jobs], marker_color=WAITING, name="waiting",
                       showlegend=index == 1, legendgroup="waiting",
                       hovertemplate="%{y} waited %{x:.0f} s<extra></extra>")
        figure.add_bar(row=index, col=1, orientation="h", y=labels, base=[j["started (s)"] for j in jobs],
                       x=[j["ran (s)"] for j in jobs], marker_color=COLORS[name], name=f"running ({name})",
                       customdata=[j["borrowed from"] or "nobody" for j in jobs],
                       hovertemplate="%{y} ran %{x:.0f} s, borrowed from %{customdata}<extra></extra>")
        figure.update_yaxes(autorange="reversed", row=index, col=1, tickfont=dict(size=10))

    longest = max((r["finished (s)"] or 0) for name in names for r in rows[name])
    figure.update_xaxes(range=[0, longest * 1.02])
    figure.update_xaxes(title_text="seconds since the first request", row=len(names), col=1)
    figure.update_layout(barmode="overlay")
    height = sum(max(len(rows[n]), 8) * 17 for n in names) + 120
    return _style(figure, height)
