"""Prepare the local environment and run the P(M) simulator."""

import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
import venv
import webbrowser


ROOT = Path(__file__).resolve().parent


def simulator_running(url):
    """Identify the simulator before reusing an occupied local port."""
    try:
        with urlopen(f"{url}/openapi.json", timeout=1) as response:
            description = json.load(response)
        info = description.get("info") if isinstance(description, dict) else None
        return isinstance(info, dict) and info.get("title") == "P(M) Framework Simulator"
    except (OSError, URLError, ValueError):
        return False


def environment_python():
    """Install requirements on first use or after requirements change."""
    directory = ROOT / ".venv"
    executable = directory / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not executable.is_file():
        print("Creating the simulator's Python environment…", flush=True)
        venv.EnvBuilder(with_pip=True).create(directory)

    requirements = ROOT / "requirements.txt"
    fingerprint = hashlib.sha256(requirements.read_bytes()).hexdigest()
    stamp = directory / ".simulator-requirements.sha256"
    # Probe imports too, so removing a dependency triggers a repair even when
    # the requirements file has the same contents as the last successful setup.
    installed = subprocess.run(
        [str(executable), "-c", "import duckdb, fastapi, requests, uvicorn"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode == 0
    if not stamp.is_file() or stamp.read_text().strip() != fingerprint or not installed:
        print("Installing simulator dependencies…", flush=True)
        subprocess.run(
            [str(executable), "-m", "pip", "install", "-r", str(requirements)],
            cwd=ROOT,
            check=True,
        )
        stamp.write_text(fingerprint + "\n", encoding="ascii")
    return executable


def port_number(value):
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("Choose a port between 1 and 65535.")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=port_number, default=8000)
    parser.add_argument("--no-browser", action="store_true", help="Start without opening a browser tab.")
    arguments = parser.parse_args()
    if sys.version_info < (3, 11):
        raise RuntimeError("Python 3.11 or later is required to start the simulator.")
    url = f"http://127.0.0.1:{arguments.port}"

    if simulator_running(url):
        print(f"Simulator is already running at {url}", flush=True)
        if not arguments.no_browser:
            webbrowser.open(url)
        return 0
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", arguments.port)) == 0:
            raise RuntimeError(f"Port {arguments.port} is in use. Start with --port 8001 to use another port.")

    executable = environment_python()
    print(f"Starting the simulator at {url}", flush=True)
    print("Press Ctrl+C in this window to stop the simulator.", flush=True)
    # Resolve the repository independently of the caller's working directory.
    # Keep the server in the foreground so its logs and stop control are visible.
    server = subprocess.Popen(
        [str(executable), "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", str(arguments.port)],
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if server.poll() is not None:
                return server.returncode
            if simulator_running(url):
                print(f"Simulator ready at {url}", flush=True)
                if not arguments.no_browser:
                    webbrowser.open(url)
                return server.wait()
            time.sleep(0.25)
        raise RuntimeError("The server did not become ready. Check the server messages above.")
    except KeyboardInterrupt:
        return 0
    finally:
        # Stop only the child created by this launcher. Partial dataset downloads
        # remain in the cache and resume when requested after the next launch.
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Could not start the simulator. {error}", file=sys.stderr)
        sys.exit(1)
