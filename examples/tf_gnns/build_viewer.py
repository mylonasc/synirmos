"""Build the offline interactive viewer for the pinned tf_gnns slice.

Reads the local checkout plus recorded GitHub evidence (no network, no model
calls), collects the same slice as ``runbook.py`` through ``pipeline.py``, and
writes ``viewer.json`` (bounded deterministic payload) plus ``viewer.html``
(self-contained interactive page, no CDN) under the selected output directory.
Historical ``artifacts/`` are never touched.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline import collect_slice
from viewer import VIEWER_FORMAT, build_viewer_payload, render_viewer_html

HERE = Path(__file__).resolve().parent
RUN_ID = "viewer-live"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build the offline tf_gnns viewer export")
    parser.add_argument("--config", type=Path, default=HERE / "config.toml")
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=HERE / "output" / "viewer")
    parser.add_argument("--max-nodes", type=int, default=800)
    parser.add_argument("--max-edges", type=int, default=2500)
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    horizon = datetime.now(UTC)

    data = collect_slice(args.checkout, args.cache, args.config, run_id=RUN_ID, horizon=horizon)
    payload = build_viewer_payload(
        data,
        run_id=RUN_ID,
        horizon=horizon,
        max_nodes=args.max_nodes,
        max_edges=args.max_edges,
    )
    (args.output / "viewer.json").write_text(json.dumps(payload, indent=1), encoding="utf-8")
    (args.output / "viewer.html").write_text(render_viewer_html(payload), encoding="utf-8")
    kinds = payload["meta"]["counts"]
    print(
        f"viewer: {len(payload['nodes'])} nodes ({kinds}) "
        f"{payload['meta']['counts']['links']} edges drawn; "
        f"omitted={payload['meta']['omitted']} gaps={payload['meta']['gaps']}"
    )
    print(f"wrote {args.output / 'viewer.json'} and {args.output / 'viewer.html'}")
    assert payload["format"] == VIEWER_FORMAT


if __name__ == "__main__":
    main()
