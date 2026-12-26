import unittest
from unittest.mock import patch

from bp_assess.kalinka import Queue


class FakeCore(Queue):
    def __init__(self):
        super().__init__("http://localhost", 5)
        self.tracks = ["existing"]
        self.output = "bp_assess"
        self.states = []
        self.calls = []
        self.fail = False
        self.change = False
        self.repeat = False

    def request(self, path, method="GET", data=None):
        self.calls.append((method, path))
        if path == "/renderer/active":
            return {"renderer_id": "here"}
        if path == "/renderer/here/config":
            return {"sections": [{"fields": [{"path": "output.device", "value": self.output}]}]}
        if path == "/server/version":
            return {"queue": {"keep_playing": False}}
        if path == "/queue/mode":
            return {"shuffle": False, "repeat_single": False, "repeat_all": self.repeat}
        if path == "/queue/state":
            if self.states:
                return self.states.pop(0)
            return {"state": "STOPPED"}
        if path.startswith("/queue/list?"):
            start = int(path.split("=")[1].split("&")[0])
            return {"total": len(self.tracks), "items": [{"id": t} for t in self.tracks[start:]]}
        if path == "/queue/add" and method == "POST":
            self.tracks.extend(data)
            return {"count": len(data)}
        if path == "/queue/play?index=1" and method == "PUT":
            if self.fail:
                raise RuntimeError("player failed")
            self.states = [{"state": "STOPPED"}, {"state": "BUFFERING"}]
            for i, track in enumerate(self.tracks[1:], 1):
                self.states.append({"state": "PLAYING", "index": i, "current_track": {"id": track}})
            if self.change:
                self.tracks.append("other")
            return {}
        if path.startswith("/queue/remove?index=") and method == "POST":
            self.tracks.pop(int(path.split("=")[1]))
            return {}
        raise AssertionError(f"unexpected {method} {path}")


@patch("bp_assess.kalinka.time.sleep")
class QueueTests(unittest.TestCase):
    def test_appends_and_removes_only_own_items(self, sleep):
        q = FakeCore()
        q.play(["AB"])
        q.play(["A", "B"])
        self.assertEqual(q.tracks, ["existing"])
        self.assertEqual(q.calls.count(("PUT", "/queue/play?index=1")), 2)
        self.assertEqual(q.calls[-1], ("POST", "/queue/remove?index=1"))

    def test_cleanup_on_error(self, sleep):
        q = FakeCore()
        q.fail = True
        with self.assertRaisesRegex(RuntimeError, "player failed"):
            q.play(["A", "B"])
        self.assertEqual(q.tracks, ["existing"])

    def test_protect_concurrent_queue_edits(self, sleep):
        q = FakeCore()
        q.change = True
        with self.assertRaisesRegex(RuntimeError, "queue changed"):
            q.play(["A", "B"])
        self.assertEqual(q.tracks, ["existing", "A", "B", "other"])

    def test_preflight(self, sleep):
        q = FakeCore()
        q.output = "hw:0"
        with self.assertRaisesRegex(RuntimeError, "select bp_assess"):
            q.play(["A", "B"])
        q.output = "bp_assess"
        q.repeat = True
        with self.assertRaisesRegex(RuntimeError, "repeat"):
            q.play(["A", "B"])
        self.assertEqual(q.tracks, ["existing"])
        self.assertTrue(all(method == "GET" for method, _ in q.calls))
