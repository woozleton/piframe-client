"""The companion music player's shutdown: it must end a running mpv without waiting on its own lock."""
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))  # noqa: E402

import piframe_client  # noqa: E402


class _Running:
    """An mpv that is running until told to quit."""

    def __init__(self):
        self.quit = False
        self.killed = False

    def poll(self):
        return 0 if self.quit or self.killed else None

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True


def test_shutdown_with_music_playing_does_not_wait_on_its_own_lock(monkeypatch):
    companion = piframe_client.MpvCompanion(piframe_client.ClockSync())
    process = _Running()
    companion.process = process
    sent = []

    def fake_raw(cmd):
        sent.append(cmd)
        process.quit = True
        return True

    monkeypatch.setattr(companion, "_send_raw", fake_raw)
    done = threading.Event()

    def run():
        companion.shutdown()
        done.set()

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert done.wait(5.0), "shutdown() never came back: it waited on a lock it already held"
    assert sent == [["quit"]]
    assert companion.process is None


def test_shutdown_with_no_music_sends_nothing(monkeypatch):
    companion = piframe_client.MpvCompanion(piframe_client.ClockSync())
    sent = []
    monkeypatch.setattr(companion, "_send_raw", lambda cmd: sent.append(cmd) or True)
    companion.shutdown()
    assert sent == [] and companion.process is None
