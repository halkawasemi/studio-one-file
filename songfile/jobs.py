"""File-backed jobs for the allowlisted batch and single-song operations."""

import errno
import json
import os
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .batch import _apply_song, _batch_args, _linked, _operation, _path, batch_apply

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_ID = re.compile(r"[0-9a-f]{32}")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _step(step):
    if not isinstance(step, dict):
        raise ValueError("each step must be an object")
    args = dict(step)
    kind = args.pop("type", None)
    if kind == "batch":
        try:
            return {"type": kind, **_batch_args(**args)}
        except TypeError as error:
            raise ValueError(f"invalid batch step arguments: {error}") from error
    if kind in ("recipe", "mixer"):
        source = _path(args.pop("source", None), "source")
        dest = _path(args.pop("dest", None), "dest")
        if source.suffix.lower() != ".song" or dest.suffix.lower() != ".song":
            raise ValueError("source and dest must have .song extensions")
        if source.resolve() == dest.resolve():
            raise ValueError("refusing to overwrite the source .song")
        return {"source": str(source), "dest": str(dest), **_operation({"type": kind, **args})}
    raise ValueError("step type must be batch, recipe, or mixer")


def _directory(jobs_dir):
    directory = _path(jobs_dir, "jobs_dir")
    if _linked(directory):
        raise ValueError("jobs_dir must not be a symbolic link or reparse point")
    return directory


def _job_path(directory, job_id):
    if not isinstance(job_id, str) or _ID.fullmatch(job_id) is None:
        raise ValueError("invalid job_id (expected 32 lowercase hexadecimal characters)")
    path = directory / f"{job_id}.json"
    if _linked(path):
        raise ValueError("job file must not be a symbolic link or reparse point")
    return path


@contextmanager
def _lock(path, purpose, *, wait=True):
    # Lock a stable sidecar because the JSON file is replaced after each update.
    # The OS releases these locks if the runner exits, including on a crash.
    sidecar = path.with_suffix(f".{purpose}.lock")
    if _linked(sidecar):
        raise ValueError("job lock must not be a symbolic link or reparse point")
    with sidecar.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                mode = fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB)
                fcntl.flock(handle, mode)
        except OSError as error:
            if wait or error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            yield False
        else:
            yield True


def _load(path):
    with path.open(encoding="utf-8") as handle:
        job = json.load(handle)
    if job["job_id"] != path.stem:
        raise ValueError("job ID does not match filename")
    return job


def _save(path, job, *, create=False):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            prefix=".job-", suffix=".tmp", delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(job, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            if create:
                os.link(temp, path)
            else:
                os.replace(temp, path)
        finally:
            handle.close()
            temp.unlink(missing_ok=True)


def job_submit(jobs_dir, steps, name=None):
    """Validate and enqueue a job without replacing an existing job file."""
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a nonempty list")
    if name is not None and not isinstance(name, str):
        raise ValueError("name must be a string")
    directory = _directory(jobs_dir)
    steps = [_step(step) for step in steps]
    # Reject data that cannot be stored before creating the queue directory.
    json.dumps(steps, allow_nan=False)
    job_id = uuid4().hex
    directory.mkdir(parents=True, exist_ok=True)
    job = {"job_id": job_id, "state": "queued", "name": name, "created_at": _now(),
           "steps": steps, "results": [], "cancel_requested": False}
    _save(_job_path(directory, job_id), job, create=True)
    return {"job_id": job_id, "state": "queued"}


def _view(job, *, detail=False):
    view = {key: job[key] for key in ("job_id", "state", "name", "created_at", "cancel_requested")}
    results = job["results"]
    view["summary"] = {"steps": len(job["steps"]),
                       "completed": sum(row["status"] != "cancelled" for row in results),
                       "errors": sum(row["status"] == "error" for row in results)}
    if detail:
        view["results"] = results
        for field in ("started_at", "finished_at"):
            if field in job:
                view[field] = job[field]
    return view


def _read_status(path, *, detail=False):
    if not path.is_file():
        raise FileNotFoundError("job not found")
    with _lock(path, "state"):
        job = _load(path)
        view = _view(job, detail=detail)
        if job["state"] == "running":
            with _lock(path, "run", wait=False) as acquired:
                view["interrupted"] = acquired
        return view


def job_status(jobs_dir, job_id=None):
    """Return one job status or a creation-ordered summary of the queue."""
    directory = _directory(jobs_dir)
    if job_id is not None:
        return _read_status(_job_path(directory, job_id), detail=True)
    rows = [_read_status(_job_path(directory, path.stem)) for path in directory.glob("*.json")
            if path.suffix == ".json" and _ID.fullmatch(path.stem) and not _linked(path)]
    return {"jobs": sorted(rows, key=lambda row: (row["created_at"], row["job_id"]))}


def job_cancel(jobs_dir, job_id):
    """Cancel a queued job or request cancellation at the next safe boundary."""
    path = _job_path(_directory(jobs_dir), job_id)
    if not path.is_file():
        raise FileNotFoundError("job not found")
    with _lock(path, "state"):
        job = _load(path)
        if job["state"] in ("queued", "running"):
            job["cancel_requested"] = True
            if job["state"] == "queued":
                job["state"] = "cancelled"
                job["finished_at"] = _now()
            _save(path, job)
        return _view(job, detail=True)


def _song_result(row):
    result = {key: row[key] for key in ("source", "dest", "status")}
    if row["status"] == "error":
        # Parser exceptions may contain song data; keep those out of the queue.
        if "verification" in row:
            result["reason"] = "CRC verification failed"
        elif "error_type" in row:
            result["reason"] = f"song operation failed ({row['error_type']})"
        else:
            result["reason"] = "song input or output path failed validation"
    elif row["status"] == "skipped":
        result["reason"] = row["reason"]
    else:
        verification = row["result"].get("verification")
        if verification is not None:
            result["crc_verified"] = verification["only_intended_changed"]
    return result


def _run_step(step, cancelled):
    args = _step(step)
    kind = args["type"]
    if kind == "batch":
        del args["type"]
        result = batch_apply(**args, _cancelled=cancelled)
        status = "done"
        if "error" in result or result["summary"]["error"]:
            status = "error"
        if result["cancelled"]:
            status = "cancelled"
        row = {"status": status, "summary": result["summary"], "dry_run": result["dry_run"],
               "songs": [_song_result(song) for song in result["songs"]]}
        if "error" in result:
            row["reason"] = result["error"]
        return row
    source = Path(args.pop("source"))
    dest = Path(args.pop("dest"))
    song = _song_result(_apply_song(source, dest, args, False))
    return {"status": "error" if song["status"] == "error" else "done", "song": song}


def _run_claimed(path, *, queued_only):
    with _lock(path, "state"):
        job = _load(path)
        state = job["state"]
        if state != "queued" and (queued_only or state != "running"):
            return None if queued_only else _view(job, detail=True)
        job["state"] = "running"
        job.setdefault("started_at", _now())
        _save(path, job)

    def cancelled():
        with _lock(path, "state"):
            return _load(path)["cancel_requested"]

    completed = {result["index"] for result in job["results"]}
    for index, step in enumerate(job["steps"]):
        if cancelled():
            break
        if index in completed:
            continue
        try:
            result = _run_step(step, cancelled)
        except Exception as error:
            result = {"status": "error", "reason": f"step execution failed ({type(error).__name__})"}
        with _lock(path, "state"):
            job = _load(path)
            job["results"].append({"index": index, "type": step["type"], **result})
            _save(path, job)

    with _lock(path, "state"):
        job = _load(path)
        if job["cancel_requested"]:
            job["state"] = "cancelled"
        elif any(result["status"] == "error" for result in job["results"]):
            job["state"] = "failed"
        else:
            job["state"] = "done"
        job["finished_at"] = _now()
        _save(path, job)
        return _view(job, detail=True)


def job_run(jobs_dir, job_id=None):
    """Execute a named job or claim the oldest queued job."""
    directory = _directory(jobs_dir)
    if job_id is not None:
        path = _job_path(directory, job_id)
        if not path.is_file():
            raise FileNotFoundError("job not found")
        with _lock(path, "run", wait=False) as acquired:
            if acquired:
                return _run_claimed(path, queued_only=False)
        return _read_status(path, detail=True)

    for row in job_status(directory)["jobs"]:
        if row["state"] != "queued":
            continue
        path = _job_path(directory, row["job_id"])
        with _lock(path, "run", wait=False) as acquired:
            if acquired:
                result = _run_claimed(path, queued_only=True)
                if result is not None:
                    return result
    return {"job_id": None, "state": "idle"}
