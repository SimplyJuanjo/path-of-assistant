"""Run a private FastAPI server for the lifetime of the standalone overlay."""

import os
import sys
import threading

import uvicorn


def main(port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(
        "app.main:app", host="127.0.0.1", port=port, timeout_graceful_shutdown=5
    ))

    def watch_owner() -> None:
        # Only the overlay holds the pipe's write end. Closing it or exiting
        # unexpectedly signals EOF without a public HTTP shutdown endpoint.
        try:
            os.read(sys.stdin.fileno(), 1)
        except OSError:
            pass
        server.should_exit = True

    threading.Thread(target=watch_owner, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main(int(sys.argv[1]))
