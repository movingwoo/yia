import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

PID = Path("runtime/yia.pid")


def acquire():
    PID.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    file = PID.open("a+")
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        file.close()
        return None
    return file


def running_pid():
    lock = acquire()
    if lock:
        lock.close()
        return None
    try:
        pid = int(PID.read_text().strip())
        return pid if pid > 1 else None
    except (ValueError, FileNotFoundError):
        return None


def stamp(lock, pid):
    lock.seek(0)
    lock.truncate()
    lock.write(f"{pid}\n")
    lock.flush()


def start():
    lock = acquire()
    if not lock:
        return 1
    with lock, Path("runtime/yia.log").open("a") as log:
        child = subprocess.Popen(
            [sys.executable, "-m", "yia", "run"],
            env={**os.environ, "YIA_LOCK_FD": str(lock.fileno())},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            pass_fds=(lock.fileno(),),
        )
        stamp(lock, child.pid)
        try:
            return child.wait(timeout=0.7)
        except subprocess.TimeoutExpired:
            return 0


def inherit_or_acquire():
    fd = os.environ.pop("YIA_LOCK_FD", None)
    if fd is None:
        lock = acquire()
        if lock:
            stamp(lock, os.getpid())
        return lock
    if not os.path.samestat(os.fstat(int(fd)), PID.stat()):
        raise ValueError("PID 잠금 불일치")
    lock = os.fdopen(int(fd), "a+")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.set_inheritable(lock.fileno(), False)
    return lock


def stop():
    pid = running_pid()
    if not pid:
        return 0
    os.kill(pid, signal.SIGTERM)
    for _ in range(200):
        if running_pid() != pid:
            return 0
        time.sleep(0.1)
    return 1
