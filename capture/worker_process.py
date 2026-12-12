"""Supervise the optional indexer without importing its inference runtime in the recorder."""
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from uuid import uuid4

from webapp.paths import ROOT


LOG = logging.getLogger(__name__)
WORKER_OPTIONS = ("model", "reid_device", "fps", "confidence", "min_width_ratio", "min_height_ratio", "device")
PYTHON_FAILURE = 65
FINAL_DRAIN_SECONDS = 60
_BOOTSTRAP = ("import runpy,sys;sys.path.insert(0,sys.argv.pop(1));"
              "runpy.run_module('capture.index_job',run_name='__main__')")


class WorkerSupervisor:
    def __init__(self, queue, workspace, camera, options):
        self.queue = queue
        self.workspace = Path(workspace).resolve()
        self.camera = camera
        # Only indexing options cross this boundary. Never forward the camera Namespace.
        self.options = {k: v for k, v in (options or {}).items() if k in WORKER_OPTIONS and v is not None}
        self.done = Event()
        self.thread = Thread(target=self._run, name="capture-index-supervisor")

    def start(self):
        try:
            self.thread.start()
        except RuntimeError:
            self._report(uuid4().hex, "无法启动建库监控线程，录像已独立运行。", self._now())

    def finish(self):
        self.done.set()
        if self.thread.ident is not None:
            self.thread.join()

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def _report(self, attempt, detail, launched_at):
        LOG.warning("%s", detail)
        try:
            self.queue.worker_exited(attempt, detail, launched_at=launched_at)
        except Exception:
            LOG.exception("未能写入建库任务状态。")

    def _run(self):
        options = dict(self.options)
        fallback_reason = ""
        while True:
            attempt = uuid4().hex
            launched_at = self._now()
            try:
                code, timed_out = self._attempt(attempt, options, fallback_reason)
            except Exception:
                self._report(attempt, "无法启动或监控建库进程，请检查采集解释器和工作区。", launched_at)
                return
            if timed_out:
                self._report(attempt, "录像已结束，建库收尾超时。未完成的录像已留在队列。", launched_at)
                return
            if code == 0 and self.done.is_set():
                return
            reason = f"建库进程退出（退出码 {code}）。"
            self._report(attempt, reason, launched_at)
            # Python errors are recorded at their source. For an unexplained native
            # exit, auto detection gets one fresh CPU process; explicit choices stand.
            if code == PYTHON_FAILURE or options.get("device", "auto") != "auto" or self.done.is_set():
                return
            options["device"] = "cpu"
            fallback_reason = f"{reason}自动检测已改用 CPU 重试。"

    def _attempt(self, attempt, options, fallback_reason):
        python = sys.executable
        env = os.environ | {"METAEYE_WEB_STATE": str(self.workspace)}
        if os.name == "nt" and sys.prefix != sys.base_prefix:
            # Match multiprocessing's Windows venv launch. Popen must own the native
            # interpreter, not a redirector that leaves its child running after kill().
            env["__PYVENV_LAUNCHER__"] = python
            python = sys._base_executable
        launch = [python, "-c", _BOOTSTRAP, str(ROOT), attempt, str(self.queue.root), self.camera,
                  json.dumps(options), fallback_reason]
        with subprocess.Popen(launch, cwd=ROOT, env=env,
                              stdin=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                              start_new_session=os.name != "nt") as process:
            try:
                while process.poll() is None:
                    if self.done.wait(0.5):
                        # D requests one final drain; EOF is reserved for unexpected owner death.
                        try:
                            process.stdin.write(b"D")
                            process.stdin.flush()
                        except BrokenPipeError:
                            pass
                        try:
                            return process.wait(timeout=FINAL_DRAIN_SECONDS), False
                        except subprocess.TimeoutExpired:
                            process.kill()
                            return process.wait(), True
                return process.returncode, False
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
