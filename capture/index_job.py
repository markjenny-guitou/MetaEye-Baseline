"""Isolated index worker. Its control pipe carries lifecycle signals only."""
from argparse import Namespace
import json
import os
import sys
from threading import Event, Thread
from time import sleep

from .queue import QueueBusy, SegmentQueue
from .worker_process import PYTHON_FAILURE


def run_worker(queue, workspace, args, attempt, *, drain=False, producer_done=None, fallback_reason=""):
    # Take the workspace lease before importing torch or allocating a detector.
    with queue.worker_attempt(attempt):
        from .__main__ import load_indexer
        from .worker import consume

        indexer = load_indexer(args)
        if fallback_reason:
            indexer.detector.fallback_reason = fallback_reason
        if getattr(args, "retry_failed", False):
            queue.retry_failed()
        queue.worker_ready(attempt)
        return consume(queue, workspace, indexer, drain=drain, producer_done=producer_done, worker_owned=True)


def watch_owner(fd, done):
    # A hard recorder exit closes its write handle, even when no Python cleanup runs.
    try:
        while True:
            try:
                signal = os.read(fd, 1)
            except BlockingIOError:
                sleep(0.25)
                continue
            if signal != b"D":
                return
            done.set()
    finally:
        os._exit(1)


def main():
    from webapp.paths import STATE

    attempt, queue_root, camera, options, reason = sys.argv[1:]
    queue = SegmentQueue(queue_root)
    done = Event()
    # A blocking CRT read (even on a dup) can deadlock native DLL initialization on Windows.
    # Use the control pipe in nonblocking mode; no buffered stdin lock is held at shutdown.
    fd = sys.stdin.fileno()
    os.set_blocking(fd, False)
    Thread(target=watch_owner, args=(fd, done), daemon=True).start()
    args = Namespace(**json.loads(options))
    while True:
        if done.is_set() and not queue.camera_backlog(camera):
            return 0
        try:
            run_worker(queue, STATE, args, attempt, producer_done=done, fallback_reason=reason)
            return 0
        except QueueBusy:
            # Another camera or the CLI worker is already processing this workspace.
            # Remain lightweight and take over if that worker exits before we finish.
            # While another worker holds the lease, a nearly simultaneous stop can
            # race its final empty claim. Check our last segment before exiting.
            sleep(1)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(f"建库任务失败：{error}", file=sys.stderr, flush=True)
        sys.exit(PYTHON_FAILURE)
