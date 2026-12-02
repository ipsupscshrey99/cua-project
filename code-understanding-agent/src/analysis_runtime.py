"""Shared runtime controls for cooperative analysis cancellation."""

import threading
import subprocess
import time
from typing import List, Mapping, Optional


class AnalysisCancelled(RuntimeError):
    """Raised when a caller cancels an active analysis."""


def raise_if_cancelled(cancel_event: Optional[threading.Event]) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise AnalysisCancelled("Analysis was cancelled by the user.")


def _terminate_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()


def run_cancellable_process(
    arguments: List[str],
    timeout: int,
    cancel_event: Optional[threading.Event],
    cwd: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> subprocess.CompletedProcess:
    process = subprocess.Popen(
        arguments,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    deadline = time.monotonic() + timeout
    while True:
        if cancel_event is not None and cancel_event.is_set():
            _terminate_process(process)
            raise AnalysisCancelled("Analysis was cancelled while an external analyzer was running.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _terminate_process(process)
            raise subprocess.TimeoutExpired(arguments, timeout)
        try:
            stdout, stderr = process.communicate(timeout=min(0.1, remaining))
            return subprocess.CompletedProcess(
                arguments, process.returncode, stdout, stderr
            )
        except subprocess.TimeoutExpired:
            continue
