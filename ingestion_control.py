"""Linux ingestion lifecycle. One dedicated session; cooperative stop by marker.

The existing flock and publication checkpoints remain authoritative. No DDL.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

LOGS = Path("logs")
LOCK = LOGS / "start_ingest.lock"
CONTROL = LOGS / "start_ingest.control.lock"
STATE = LOGS / "start_ingest.state"
STOP_ENV = "CHUNK_VECTORS_INGEST_STOP_FILE"
STOPPED = 75  # Deliberately distinguish a partial run from corpus completion.
RETRYABLE = 76  # Explicitly classified transient process-level failure.


def retryable_exception(exc):
    from source_intake import SourceError
    if isinstance(exc, SourceError):
        return exc.code in ("SOURCE_ADMISSION_TIMEOUT", "SOURCE_TRANSIENT", "SOURCE_TEMP_STORAGE_PRESSURE")
    try:
        from psycopg2 import Error
    except ImportError:
        return False
    return isinstance(exc, Error) and exc.pgcode in {
        "08000", "08001", "08003", "08006", "08007", "57P01", "57P02", "57P03", "40001", "40P01"}


def restart_settings():
    attempts=int(os.environ.get("INGEST_RESTART_MAX_ATTEMPTS", "5"))
    initial=int(os.environ.get("INGEST_RESTART_INITIAL_SECONDS", "60"))
    maximum=int(os.environ.get("INGEST_RESTART_MAX_SECONDS", "900"))
    if not 0<=attempts<=20 or not 0<=initial<=maximum<=86400:
        raise ValueError("Invalid ingestion restart limits")
    return attempts,initial,maximum


def retry_wait(stop, delay):
    deadline=time.monotonic()+delay
    while not stop.exists():
        remaining=deadline-time.monotonic()
        if remaining<=0:
            return True
        time.sleep(min(.2,remaining))
    return False


def stop_requested():
    path = os.environ.get(STOP_ENV)
    return bool(path and Path(path).exists())


def proc(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        if fields[0] == "Z":
            return None
        return int(fields[2]), int(fields[3]), int(fields[19])  # pgid, sid, start
    except (OSError, ValueError, IndexError):
        return None


def members(group):
    out = {}
    for path in Path("/proc").iterdir():
        if path.name.isdigit():
            pid = int(path.name)
            info = proc(pid)
            if info and info[:2] == (group, group):
                out[pid] = info
    return out


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def read_state():
    if not STATE.exists():
        return None
    state = json.loads(STATE.read_text())
    if (set(state) != {"pid", "start", "boot", "run"}
            or type(state["pid"]) is not int or state["pid"] <= 1
            or type(state["start"]) is not int or state["start"] <= 0
            or not isinstance(state["boot"], str)
            or not isinstance(state["run"], str)
            or not re.fullmatch(r"ingest-[A-Za-z0-9_-]+", state["run"])):
        raise ValueError("Invalid ingestion state; inspect manually")
    return state


def lock_free():
    with LOCK.open("a+") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False


def has_lock_inode(pid):
    try:
        return any(os.path.samefile(fd, LOCK) for fd in Path(f"/proc/{pid}/fd").iterdir()
                   if fd.exists())
    except OSError:
        return False


def verified_members(state):
    """Never target a caller session, another boot, or a recycled leader."""
    if state is None or state["boot"] != boot_id():
        return {}
    group = state["pid"]
    current = members(group)
    if not current:
        return {}
    if group == os.getpgrp() or group == os.getsid(0):
        raise RuntimeError("Refusing to target caller's session")
    if group in current:
        if current[group][2] != state["start"]:
            raise RuntimeError("Ingestion session identity changed; inspect manually")
    elif lock_free() or not any(has_lock_inode(pid) for pid in current):
        raise RuntimeError("Cannot verify orphaned ingestion session; inspect manually")
    return current


def marker(state):
    return LOGS / state["run"] / "stop.requested"


def request_stop(path):
    # Per-run directory: a stale marker can never stop a later run.
    path.touch(mode=0o600, exist_ok=True)


def wait_exit(state, seconds):
    end = time.monotonic() + seconds
    while True:
        # The saved leader identity was verified before requesting stop.
        if not members(state["pid"]):
            if lock_free() or read_state() != state:
                return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)


def force_session(state):
    """Explicit emergency only: use pidfds, not a potentially recycled PID."""
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise RuntimeError("Safe force-stop requires Linux pidfd support")
    end = time.monotonic() + 10
    known = verified_members(state)
    while known:
        for pid, expected in known.items():
            try:
                fd = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            try:
                if proc(pid) == expected:
                    try:
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            finally:
                os.close(fd)
        time.sleep(0.2)
        current = members(state["pid"])
        if not current:
            break
        # Only a surviving original session member can authorize another pass.
        if not any(current.get(pid) == info for pid, info in known.items()):
            raise RuntimeError("Cannot reverify remaining session members; inspect manually")
        if time.monotonic() >= end:
            break
        known = current
    return wait_exit(state, 2)


def worker(run, fd):
    """Dedicated session leader. Keep the run lock until child work has drained."""
    if (run.parent != LOGS or not re.fullmatch(r"ingest-[A-Za-z0-9_-]+", run.name)
            or os.getpid() != os.getpgrp() or os.getpid() != os.getsid(0)
            or not os.path.samestat(os.fstat(fd), LOCK.stat())):
        raise RuntimeError("Invalid managed worker session")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    stop = run / "stop.requested"
    env = {**os.environ, STOP_ENV: str(stop.resolve())}
    signal.signal(signal.SIGTERM, lambda *_: request_stop(stop))
    signal.signal(signal.SIGINT, lambda *_: request_stop(stop))
    extra = ["--disposal-policy-reference", os.environ["DISPOSAL_REF"]] if os.environ.get("DISPOSAL_REF") else []
    rc = 1
    mirror = True
    try:
        with (run / "console.log").open("ab", buffering=0) as log:
            attempts,initial,maximum=restart_settings()
            for attempt in range(attempts+1):
                for args in (["init", "--apply"], ["run", "--apply", "--dispose-after-text", *extra]):
                    if stop.exists():
                        rc = STOPPED
                        break
                    rc = 1
                    child = subprocess.Popen([sys.executable, "-u", "production.py", *args],
                                             env=env, pass_fds=(fd,), stdin=subprocess.DEVNULL,
                                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    with child.stdout:
                        for line in child.stdout:
                            log.write(line)
                            if mirror:
                                try:
                                    sys.stdout.buffer.write(line)
                                    sys.stdout.buffer.flush()
                                except (BrokenPipeError, OSError):
                                    mirror = False
                    rc = child.wait()
                    if rc < 0:
                        rc = 128 - rc
                    if rc:
                        break
                if stop.exists() or rc!=RETRYABLE or attempt==attempts:
                    break
                # Do not start a second coordinator while an orphaned child
                # from the previous attempt could still own work.
                deadline=time.monotonic()+10
                while set(members(os.getpid()))-{os.getpid()} and time.monotonic()<deadline:
                    time.sleep(.2)
                if set(members(os.getpid()))-{os.getpid()}:
                    log.write(b"Automatic restart refused: previous child processes remain\n")
                    rc=1
                    break
                delay=min(maximum,initial*2**attempt)
                message=f"Recoverable exit {rc}; restart {attempt+1}/{attempts} in {delay}s from existing checkpoints\n"
                log.write(message.encode())
                if mirror:
                    try:
                        sys.stdout.write(message);sys.stdout.flush()
                    except (BrokenPipeError,OSError):
                        mirror=False
                if not retry_wait(stop,delay):
                    rc=STOPPED
                    break
        if stop.exists() and rc == 0:
            rc = STOPPED
        return rc
    finally:
        (run / "result.txt").write_text(f"exit_code={rc}\n")


def start():
    with CONTROL.open("a+") as control:
        fcntl.flock(control, fcntl.LOCK_EX)
        old = read_state()
        if verified_members(old):
            raise RuntimeError("Ingestion already running in this checkout")
        with LOCK.open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Ingestion lock held by an unmanaged or previous launcher") from None
            run = LOGS / Path(tempfile.mkdtemp(prefix="ingest-" + time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + "-", dir=LOGS)).name
            stop = run / "stop.requested"
            old_handlers = {sig: signal.signal(sig, lambda *_: request_stop(stop)) for sig in (signal.SIGINT, signal.SIGTERM)}
            try:
                child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "_worker", str(run), str(lock.fileno())],
                                         start_new_session=True, pass_fds=(lock.fileno(),), stdin=subprocess.DEVNULL)
                info = proc(child.pid)
                if not info or info[:2] != (child.pid, child.pid):
                    request_stop(stop)
                    child.wait()
                    raise RuntimeError("Could not verify dedicated ingestion session")
                state = {"pid": child.pid, "start": info[2], "boot": boot_id(), "run": run.name}
                try:
                    temp = run / "state.tmp"
                    temp.write_text(json.dumps(state) + "\n")
                    os.replace(temp, STATE)
                except BaseException:
                    request_stop(stop)
                    child.wait()
                    raise
                print(f"Ingestion session {child.pid}; log: {run / 'console.log'}", flush=True)
                # Child inherited the same flock open-file description. Parent
                # releases only its own descriptor, not LOCK_UN.
                control.close()
                rc = child.wait()
                return rc if rc >= 0 else 128 - rc
            finally:
                for sig, handler in old_handlers.items():
                    signal.signal(sig, handler)


def operate(command, timeout):
    with CONTROL.open("a+") as control:
        fcntl.flock(control, fcntl.LOCK_EX)
        state = read_state()
        current = verified_members(state)
        if not current:
            if not lock_free():
                raise RuntimeError("Ingestion lock held without a verified managed session; inspect manually")
            print("Ingestion stopped")
            return 0
        if command == "status":
            print(f"Ingestion {'DRAINING' if marker(state).exists() else 'RUNNING'}; session={state['pid']}; log={LOGS/state['run']/'console.log'}")
            return 0
        if command == "force-stop":
            print("Emergency force-stop: active work may require checkpoint recovery", flush=True)
            return 0 if force_session(state) else 1
        request_stop(marker(state))
        print(f"Graceful stop requested for session {state['pid']}; no new admissions", flush=True)
    if wait_exit(state, timeout):
        print("Ingestion stopped; committed checkpoints preserved")
        return 0
    print("Ingestion is still draining. No workers were killed. Use --status or explicitly --force-stop if necessary.", file=sys.stderr)
    return 1


def main():
    os.umask(0o077)
    LOGS.mkdir(exist_ok=True)
    if len(sys.argv) == 4 and sys.argv[1] == "_worker":
        return worker(Path(sys.argv[2]), int(sys.argv[3]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("start", "status", "stop", "restart", "force-stop"))
    args = parser.parse_args()
    try:
        timeout = int(os.environ.get("INGEST_STOP_TIMEOUT_SECONDS", "1800"))
        if not 0 <= timeout <= 86400:
            raise ValueError("Invalid INGEST_STOP_TIMEOUT_SECONDS (0..86400)")
        if args.command == "start":
            return start()
        if args.command == "restart":
            rc = operate("stop", timeout)
            return rc or start()
        return operate(args.command, timeout)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Ingestion control: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
