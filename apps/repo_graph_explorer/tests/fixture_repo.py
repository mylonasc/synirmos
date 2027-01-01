"""Build a deterministic repo for HTTP tests and serve it for browser tests."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import pygit2

from apps.repo_graph_explorer.build import build
from apps.repo_graph_explorer.server import make_server

CORE = b'"""Core engine."""\n\n\nclass Engine:\n    """Runs the pipeline."""\n\n    def run(self, value):\n        """Run the engine on a value."""\n        return value + 1\n'
INIT = b'"""Package root."""\nfrom .core import Engine\n'
README = b"# Guide\n\nSee the engine [core module](src/pkg/core.py).\n"


def make_repo(repo: Path) -> Path:
    repo.mkdir()
    git = pygit2.init_repository(str(repo))
    signature = pygit2.Signature("Fixture", "fixture@example.test", time=1_700_000_000)

    def commit(files, message, parents):
        index = pygit2.Index()
        for name, raw in files.items():
            entry = pygit2.IndexEntry(name, git.create_blob(raw), pygit2.enums.FileMode.BLOB)
            index.add(entry)
        return str(
            git.create_commit("HEAD", signature, signature, message, index.write_tree(git), parents)
        )

    files = {"src/pkg/__init__.py": INIT, "src/pkg/core.py": CORE, "docs/README.md": README}
    first = commit(files, "initial", [])
    commit({**files, "docs/README.md": README + b"\n## Setup\n"}, "docs: setup", [first])
    return repo


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, required=True)
    cli.add_argument("--snapshot", type=Path)
    cli.add_argument("--no-index", action="store_true")
    args = cli.parse_args()
    with TemporaryDirectory(prefix="repo-explorer-e2e-") as temp:
        workspace = args.snapshot
        if workspace is None:
            root = Path(temp)
            repo = make_repo(root / "demo")
            workspace = root / "snapshot"
            manifest = build(str(repo), workspace, commits=5, hybrid_index=not args.no_index)
            if not args.no_index and not manifest["index_ready"]:
                raise RuntimeError("Browser tests require the hybrid index; install the rag extra.")
        with make_server(workspace, port=args.port) as server:
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.session.close()


if __name__ == "__main__":
    main()
