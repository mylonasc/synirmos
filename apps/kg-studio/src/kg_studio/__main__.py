"""Command-line entry point for the local KG Studio server."""

from __future__ import annotations

import argparse
import threading
import webbrowser

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _open_browser(url: str) -> None:
    timer = threading.Timer(1.0, lambda: webbrowser.open(url))
    timer.daemon = True
    timer.start()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="kg-studio",
        description="Run the local KG Studio review UI and API.",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="bind address (default: %(default)s)")
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help="port to listen on (default: %(default)s)"
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open a browser tab once the server is listening",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="restart the server when Python sources change (development only)",
    )
    args = parser.parse_args(argv)

    import uvicorn

    url = f"http://{args.host}:{args.port}/"
    if not args.no_browser:
        _open_browser(url)
    print(f"KG Studio listening on {url} (press Ctrl+C to stop)")
    uvicorn.run(
        "kg_studio.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()
