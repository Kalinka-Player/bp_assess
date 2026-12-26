"""Kalinka Core's HTTP queue API. Leave existing tracks and settings in place."""

from hashlib import md5
import json
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


def local_id(path):
    # The localfiles indexer assigns this ID on first import. Renamed tracks
    # keep their old IDs, for which the CLI accepts an explicit triplet.
    key = md5(str(path).encode(), usedforsecurity=False).hexdigest()[:16]
    return f"kalinka:localfiles:track:track_{key}"


class Queue:
    def __init__(self, url, timeout):
        self.url = url.rstrip("/")
        self.timeout = timeout

    def request(self, path, method="GET", data=None):
        body = None if data is None else json.dumps(data).encode()
        req = Request(
            self.url + path, data=body, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with urlopen(req, timeout=8) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(
                f"{method} {path}: HTTP {exc.code} " f"{exc.read(300).decode(errors='replace')}"
            ) from exc

    def ready(self):
        renderer = self.request("/renderer/active")["renderer_id"]
        if not renderer:
            raise RuntimeError("no active Kalinka renderer")
        config = self.request(f"/renderer/{quote(renderer, safe='')}/config")
        fields = {
            f["path"]: f.get("value") for section in config["sections"] for f in section["fields"]
        }
        if fields.get("output.device") != "bp_assess":
            raise RuntimeError("select bp_assess on the active renderer before playback")
        if self.request("/queue/state")["state"] != "STOPPED":
            raise RuntimeError("stop Kalinka playback before testing")
        mode = self.request("/queue/mode")
        if any(mode[k] for k in ("shuffle", "repeat_single", "repeat_all")):
            raise RuntimeError("disable shuffle and repeat before testing")
        if self.request("/server/version").get("queue", {}).get("keep_playing"):
            raise RuntimeError("disable Keep playing before testing")

    def verify_tracks(self, ids):
        for track in ids:
            try:
                found = self.request("/get/" + quote(track, safe=":")).get("track")
                if not found or found.get("id") != track:
                    raise RuntimeError(f"track not found: {track}")
            except RuntimeError as exc:
                raise RuntimeError(f"{exc}. Index fixtures first or supply --ids AB A B") from exc

    def tail(self, offset):
        page = self.request(f"/queue/list?offset={offset}&limit=3")
        return page["total"], [track["id"] for track in page["items"]]

    def check_tail(self, offset, ids):
        if self.tail(offset) != (offset + len(ids), ids):
            raise RuntimeError("queue changed or partially resolved, leaving it untouched")

    def play(self, ids):
        self.ready()
        start, _ = self.tail(0)
        reply = self.request("/queue/add", "POST", ids)
        if reply["count"] != len(ids):
            raise RuntimeError("partial queue add, check the queue before retrying")
        self.check_tail(start, ids)
        try:
            self.request(f"/queue/play?index={start}", "PUT")
            end = time.monotonic() + self.timeout
            seen = set()
            while time.monotonic() < end:
                state = self.request("/queue/state")
                status = state["state"]
                if status == "ERROR":
                    raise RuntimeError(f"Kalinka playback error: {state.get('message')}")
                if status == "PLAYING":
                    index = state["index"]
                    track = (state.get("current_track") or {}).get("id")
                    if index not in range(start, start + len(ids)) or track != ids[index - start]:
                        raise RuntimeError("unexpected track playing")
                    seen.add(index)
                if seen and status == "STOPPED":
                    if len(seen) != len(ids):
                        raise RuntimeError("playback stopped before all test tracks played")
                    return
                time.sleep(0.1)
            raise TimeoutError("timed out waiting for Kalinka playback to complete")
        finally:
            self.check_tail(start, ids)
            state = self.request("/queue/state")
            if state["state"] != "STOPPED":
                if (state.get("current_track") or {}).get("id") not in ids:
                    raise RuntimeError("playback changed, leaving the queue untouched")
                self.request("/queue/stop", "PUT")
            for i in reversed(range(len(ids))):
                self.check_tail(start, ids[: i + 1])
                self.request(f"/queue/remove?index={start + i}", "POST")
