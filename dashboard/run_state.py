import fcntl
import json
import os
import tempfile
from pathlib import Path


ACTIVE_RUN_FILENAME = ".active-run.json"
LOCK_FILENAME = ".runner.lock"


def acquire_run_lock(reports_root: Path):
    reports_root.mkdir(parents=True, exist_ok=True)
    lock_file = (reports_root / LOCK_FILENAME).open("a+")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    return lock_file


def is_run_lock_held(reports_root: Path) -> bool:
    reports_root.mkdir(parents=True, exist_ok=True)
    with (reports_root / LOCK_FILENAME).open("a+") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        return False


def read_active_run(reports_root: Path):
    state_path = reports_root / ACTIVE_RUN_FILENAME
    if not state_path.is_file():
        return None
    with state_path.open(encoding="utf-8") as state_file:
        return json.load(state_file)


def read_run_state(report_dir: Path):
    state_path = report_dir / "run.json"
    if not state_path.is_file():
        return {}
    with state_path.open(encoding="utf-8") as state_file:
        return json.load(state_file)


def update_run_state(report_dir: Path, updates: dict):
    state = read_run_state(report_dir)
    state.update(updates)
    _write_json(report_dir / "run.json", state)
    _write_json(report_dir.parent / ACTIVE_RUN_FILENAME, state)
    return state


def _write_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as state_file:
            json.dump(data, state_file, ensure_ascii=True)
            state_file.flush()
            os.fsync(state_file.fileno())
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)