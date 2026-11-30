"""RH-11 runbook: answer the six user-visible questions on the live slice.

Builds the full pipeline from read-only evidence (local Git clone, cached
GitHub responses — no network, no model calls), writes ``report.md`` and
``slice.svg`` under ``--output``, and prints a summary. Input evidence is
selected explicitly through ``--checkout`` and ``--cache``.
Re-running reproduces the same answers for the same evidence.
"""

import argparse
from datetime import UTC, datetime
from pathlib import Path

from pipeline import collect_slice

from synirmos.reporting.repository.inspection import Inspector
from synirmos.reporting.viz import render_slice_svg

HERE = Path(__file__).resolve().parent
RUN_ID = "runbook-live"


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect the tf_gnns reference workload")
    parser.add_argument("--config", type=Path, default=HERE / "config.toml")
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=HERE / "output")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    data = collect_slice(args.checkout, args.cache, args.config, run_id=RUN_ID, horizon=now)
    config = data.config
    repo_url = config.repository.url
    ids = data.ids
    selection = data.selection
    index = data.index
    discovery = data.discovery
    content = data.content
    topic_report = data.topic_report
    links = list(data.links)
    assignments = list(data.assignments)
    known_items = data.known_items
    topic_names = data.topic_names

    inspector = Inspector(
        index=index,
        discovery=discovery,
        content=content,
        links=links,
        assignments=assignments,
        info_horizon=now,
        run_id=RUN_ID,
        repository_url=repo_url,
    )

    # -- the six questions -------------------------------------------------
    ordered = sorted(selection.selected_commits, key=lambda c: c.committed_at)
    q1 = inspector.changes_in_range(ordered[0].sha, config.repository.anchor)
    merge_shas = [
        pull.merge_commit_sha for pull in discovery.pull_requests if pull.merge_commit_sha
    ]
    q2 = inspector.work_items_for_commits([config.repository.anchor, *merge_shas])
    q3_anchor = inspector.branches_containing(config.repository.anchor)
    # A positive control inside the bounded selection: the merged branch tip.
    q3_tip = inspector.branches_containing("0f05ec009fcc7e244b044273103ccc74546ee883")
    topic_counts: dict[str, int] = {}
    for assignment in assignments:
        if assignment.kind == "derived" and assignment.topic_id:
            topic_counts[assignment.topic_id] = topic_counts.get(assignment.topic_id, 0) + 1
    top_topic = max(topic_counts, key=lambda key: (topic_counts[key], key))
    q4 = inspector.topic_timeline(top_topic)
    q5 = inspector.files_for_work_item(11, now)
    explain_file = content.snapshots[0].snapshot_id if content.snapshots else ""
    q6_file = inspector.explain(explain_file)
    q6_item = inspector.explain(known_items[11])
    coverage = inspector.coverage()

    lines = [
        "# Repository-history inspection report",
        "",
        f"Run `{RUN_ID}` · horizon {now.isoformat()} · repository "
        f"`{config.repository.full_name}` @ `{config.repository.anchor[:8]}`.",
        "",
        f"Coverage: {coverage.counts} · "
        f"{len(coverage.gaps)} gaps "
        f"({', '.join(sorted({gap.code for gap in coverage.gaps})) or 'none'}).",
        "",
        "Factual links (provider, mentions, structural) are solid blue in the "
        "figure; inferred topical links are dashed amber.",
        "",
        "## Q1 — What changed across the commit range?",
        "",
        f"Range `({q1.from_sha[:8]}, {q1.to_sha[:8]}]`: "
        f"{len(q1.commits)} commits, {len(q1.changes)} file changes"
        + (" (truncated)" if q1.truncated else ""),
        "",
    ]
    for commit_summary in q1.commits[-8:]:
        lines.append(
            f"- `{commit_summary.sha[:8]}` {commit_summary.message.splitlines()[0][:80]} "
            f"([source]({commit_summary.source_url}))"
        )
    lines += ["", "## Q2 — Which work items explain those changes?", ""]
    for trace in q2:
        lines.append(
            f"- PR/issue #{trace.work_item_number} ({trace.work_item_kind}) via "
            f"**{trace.relation}**: {trace.title[:60]} — {trace.rationale[:100]}"
        )
    lines += ["", "## Q3 — Which observed branches contain these commits?", ""]
    anchor_branches = ", ".join(q3_anchor.branches)
    if not anchor_branches:
        anchor_branches = (
            "none: all observed tips postdate the anchor, and the bounded "
            "selection cannot see past its boundary parents"
        )
    lines.append(f"Anchor reachable from tips: {anchor_branches}.")
    lines.append(f"Merged tip `0f05ec00` reachable from: {', '.join(q3_tip.branches) or 'none'}.")
    lines += ["", "## Q4 — How did the top topic emerge or recur?", ""]
    lines.append(f"Top topic `{top_topic}` ({topic_counts[top_topic]} assignments):")
    for event in q4[:10]:
        lines.append(
            f"- {event.time.isoformat()} · `{event.subject_id[-24:]}` · {event.action} "
            f"conf={event.confidence:.2f}"
        )
    lines += ["", "## Q5 — Which files relate to work item #11 now?", ""]
    for related in q5[:12]:
        sections = ", ".join(related.sections[:4]) or "no headings"
        lines.append(
            f"- `{related.path}` via {related.relation} conf={related.confidence:.2f} "
            f"· sections: {sections}"
        )
    lines += ["", "## Q6 — Why was an entity labeled or connected?", ""]
    lines.append(f"Explanations for `{explain_file[-32:]}`:")
    for explanation in q6_file[:6]:
        lines.append(
            f"- **{explanation.kind}** {explanation.summary[:60]} — "
            f"{explanation.rationale[:120]} (method `{explanation.method}`)"
        )
    lines.append("Explanations for work item #11:")
    for explanation in q6_item[:6]:
        lines.append(
            f"- **{explanation.kind}** {explanation.summary[:60]} — "
            f"{explanation.rationale[:120]} (method `{explanation.method}`)"
        )
    report = "\n".join(lines) + "\n"
    (args.output / "report.md").write_text(report, encoding="utf-8")

    # -- figure --------------------------------------------------------------
    file_link_counts: dict[str, int] = {}
    for record in topic_report.links:
        file_link_counts[record.target_id] = file_link_counts.get(record.target_id, 0) + 1
    top_files = sorted(file_link_counts, key=lambda key: (-file_link_counts[key], key))[:12]
    path_of = {ids.file(snap.path): snap.path for snap in content.snapshots}
    svg_links = []
    for record in links:
        if record.relation in ("MEMBER_OF", "OF_FILE", "HAS_LABEL", "CHILD_OF", "TIP_OF"):
            continue
        svg_links.append(
            {
                "source": record.source_id,
                "target": record.target_id,
                "relation": record.relation,
                "inferred": record.method == "link-inference",
            }
        )
    shown_files = [
        fid
        for fid in top_files
        if any(link["source"] == fid or link["target"] == fid for link in svg_links)
    ]
    figure = render_slice_svg(
        commits=[
            {
                "id": ids.commit(c.sha),
                "label": f"{c.sha[:8]} {c.message.splitlines()[0][:18]}",
                "sort": c.committed_at.isoformat(),
                "title": c.message,
            }
            for c in ordered
        ],
        work_items=[
            {
                "id": known_items[item.number],
                "label": f"#{item.number} {item.title[:18]}",
                "title": item.title,
            }
            for item in discovery.work_items
        ],
        topics=[
            {"id": topic_id, "label": topic_names.get(topic_id, topic_id)[-24:]}
            for topic_id in sorted(topic_names)[:10]
        ],
        files=[{"id": fid, "label": path_of.get(fid, fid)[-24:]} for fid in shown_files],
        links=svg_links,
        meta={
            "title": f"tf_gnns slice @ {config.repository.anchor[:8]}",
            "run_id": RUN_ID,
            "horizon": now.isoformat(),
            "gaps": len(coverage.gaps),
        },
    )
    (args.output / "slice.svg").write_text(figure, encoding="utf-8")

    print(f"report: {args.output / 'report.md'}")
    print(f"figure: {args.output / 'slice.svg'}")
    print(
        f"commits={len(ordered)} items={len(discovery.work_items)} "
        f"topics={len(topic_names)} links={len(links)} "
        f"gaps={len(coverage.gaps)}"
    )


if __name__ == "__main__":
    main()
