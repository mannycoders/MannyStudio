"""Start or gracefully stop a launcher-owned instance of Manny Studio."""

import argparse
import asyncio
import hmac
import os
import secrets
import socket
import sys
import time
import webbrowser
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .providers import HTTP

HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}"
CONTROL = Path(__file__).resolve().parent.parent / ".manny" / "launcher.token"


def open_dashboard():
    for _ in range(50):
        try:
            with HTTP.open(URL + "/api/admin/health", timeout=1):
                webbrowser.open(URL)
                return
        except (OSError, URLError):
            time.sleep(0.2)


def start(browser):
    from fastapi import Header, HTTPException
    import uvicorn

    from .main import app

    with socket.socket() as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, PORT))
        except OSError:
            print(f"Port {PORT} is already in use. If Manny Studio is running, open {URL}.")
            return 1
        listener.listen()
        token = secrets.token_urlsafe(32)
        server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT))

        @app.post("/api/launcher/shutdown", include_in_schema=False)
        def shutdown(authorization: str = Header(default="")):
            if not hmac.compare_digest(authorization, "Bearer " + token):
                raise HTTPException(404)
            server.should_exit = True
            return {"status": "Stopping after current work finishes."}

        CONTROL.parent.mkdir(parents=True, exist_ok=True)
        CONTROL.unlink(missing_ok=True)
        with os.fdopen(os.open(CONTROL, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(token)
        try:
            if browser:
                Thread(target=open_dashboard, daemon=True).start()
            loop = asyncio.SelectorEventLoop if sys.platform == "win32" else None
            with asyncio.Runner(loop_factory=loop) as runner:
                runner.run(server.serve(sockets=[listener]))
            return 0 if server.started else 1
        finally:
            CONTROL.unlink(missing_ok=True)


def stop():
    if not CONTROL.is_file():
        print("No launcher-owned Manny Studio instance is running.")
        return 0
    try:
        token = CONTROL.read_text().strip()
        request = Request(URL + "/api/launcher/shutdown", method="POST",
                          headers={"Authorization": "Bearer " + token})
        with HTTP.open(request, timeout=5):
            print("Manny Studio is shutting down after the current task.")
    except (HTTPError, URLError, OSError):
        print("Unable to reach a launcher-owned Manny Studio instance.")
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("start", "stop"))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    return start(not args.no_browser) if args.action == "start" else stop()


if __name__ == "__main__":
    raise SystemExit(main())
