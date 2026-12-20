"""Feed and search a temporary derived index, isolated from configured services."""

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

from research_core.discovery_feed import advance_feed


def discover(api, binding, binary, expected, parent):
    with tempfile.TemporaryDirectory(prefix="ad-", dir=parent) as scratch:
        root = Path(scratch).resolve()
        reader, admin = root / "r", root / "a"
        if len(os.fsencode(reader)) >= 108:
            raise ValueError("Set TMPDIR to a shorter absolute path for the Linux Unix-domain socket.")
        env = {"LANG": "C.UTF-8", "PATH": "/bin:/usr/bin"}
        argv = [binary, "serve", "--database", root / "data.sqlite", "--socket", reader,
                "--writable", "--admin-socket", admin]
        process = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 15
            while not (admin.exists() and reader.exists()):
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Discovery did not bind its two local sockets")
                time.sleep(.02)
            previous = os.environ.get("RH_RESEARCH_DISCOVERY_SOCKET")
            os.environ["RH_RESEARCH_DISCOVERY_SOCKET"] = str(reader)
            try:
                return _feed_and_search(api, binding, expected, root, admin)
            finally:
                if previous is None:
                    os.environ.pop("RH_RESEARCH_DISCOVERY_SOCKET", None)
                else:
                    os.environ["RH_RESEARCH_DISCOVERY_SOCKET"] = previous
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise RuntimeError("The temporary Discovery process failed to stop cleanly")
            if process.returncode != 0:
                raise RuntimeError(f"Discovery exited with {process.returncode}")


def _feed_and_search(api, binding, expected, root, admin):
    def sink(request):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(15)
            connection.connect(str(admin))
            connection.sendall(json.dumps(request).encode() + b"\n")
            with connection.makefile("rb") as stream:
                return json.loads(stream.readline())

    def query(selection):
        result = api.execute_participant_research_read({
            "mode": "retrieve", "selection": {"purpose": "Find the exact reviewed equation.", **selection},
        }, binding=binding, participant_query_context={"cursor_mac_key": secrets.token_hex(32)})
        return result["result"]

    cut = api._store.read_metadata()["current_project_commit"]
    while True:
        page = advance_feed(api, state_path=root / "feed.json", sink=sink)
        if page["complete"]:
            break
    hits = query({"mode": "discover", "query": "4,342,914", "matching": "literal",
                  "corpora": ["internal"], "page_size": 50})
    match = next((item for item in hits["items"]
                  if item["source"]["metadata"]["source_handle"] == expected), None)
    if not match:
        raise RuntimeError("The authoritative intermediate claim was missing from Discovery")
    exact = query({"mode": "source_read", "handle": match["handle"]})
    if "4,342,914" not in exact["items"][0]["passage"]["text"]:
        raise RuntimeError("The indexed equation did not match its source")
    if cut != api._store.read_metadata()["current_project_commit"]:
        raise RuntimeError("Feeding or reading the derived index changed scientific state")
    return {"handle": expected, "sources_processed": page["sources_processed"],
            "snapshot": hits["snapshot"], "source_read": "matched"}
