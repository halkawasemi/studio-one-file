"""Synthetic .song and queue coverage for D4 and H1."""

import json
import os
import subprocess
import sys
from threading import Event, Thread

import pytest

from songfile import batch, jobs
from songfile.mcp_tools import _crc_map
from songfile.recipe import extract_recipe
from test_recipe import MIXER_XML, _make_song


MIXER = {"type": "mixer", "settings": [
    {"kind": "AudioSynthChannel", "name": "Channel01", "gain": 0.25},
]}


@pytest.fixture
def songs(tmp_path):
    folder = tmp_path / "input"
    nested = folder / "nested"
    nested.mkdir(parents=True)
    _make_song(folder, "b.SONG")
    _make_song(nested, "a.song")
    return folder


def test_batch_recursion_and_mixer_preview(tmp_path, songs):
    out = tmp_path / "output"
    dry = batch.batch_apply(songs, out, MIXER, dry_run=True)
    assert not out.exists()
    assert dry["summary"] == {"total": 2, "applied": 2, "skipped": 0, "error": 0}
    assert [row["result"]["planned_entries"] for row in dry["songs"]] == [[MIXER_XML]] * 2
    result = batch.batch_apply(songs, out, MIXER, recursive=False)
    assert result["summary"]["applied"] == 1
    assert sorted(path.name for path in out.iterdir()) == ["b_batch.SONG"]
    before = (out / "b_batch.SONG").read_bytes()
    result = batch.batch_apply(songs, out, MIXER)
    assert [row["status"] for row in result["songs"]] == ["skipped", "applied"]
    assert result["songs"][0]["reason"] == "destination already exists"
    assert (out / "b_batch.SONG").read_bytes() == before
    changed = result["songs"][1]["result"]["verification"]
    assert changed["only_intended_changed"] and changed["entries_differing"] == [MIXER_XML]
    assert (out / "nested" / "a_batch.song").is_file()


def test_batch_recipe_dry_run_and_continue_after_error(tmp_path, songs):
    invalid = songs / "a.song"
    invalid.write_bytes(b"not a zip")
    base = _make_song(tmp_path, "recipe-source.song", source=True)
    directory = tmp_path / "recipe"
    extract_recipe(base, directory)
    out = tmp_path / "output"
    op = {"type": "recipe", "recipe_dir": str(directory)}
    dry = batch.batch_apply(songs, out, op, dry_run=True)
    assert not out.exists()
    assert [row["status"] for row in dry["songs"]] == ["error", "applied", "applied"]
    assert dry["songs"][1]["result"]["applied"]
    assert dry["songs"][1]["result"]["skipped"]
    assert dry["songs"][1]["result"]["verification"] is None
    result = batch.batch_apply(songs, out, op)
    assert [row["status"] for row in result["songs"]] == ["error", "applied", "applied"]
    assert not (out / "a_batch.song").exists()
    assert result["songs"][1]["result"]["verification"]["only_intended_changed"]


def test_batch_validation_before_writes(tmp_path, songs):
    out = tmp_path / "output"
    result = batch.batch_apply(songs, out, MIXER, max_files=1)
    assert result["summary"]["total"] == 2 and "max_files" in result["error"]
    with pytest.raises(ValueError, match="operation"):
        batch.batch_apply(songs, out, {"type": "arbitrary"})
    with pytest.raises(ValueError, match="suffix"):
        batch.batch_apply(songs, out, MIXER, suffix="../outside")
    for overlap in (songs, songs / "sub", songs.parent):
        with pytest.raises(ValueError, match="overlap"):
            batch.batch_apply(songs, overlap, MIXER)
    assert not out.exists()


def test_batch_ignores_linked_inputs(tmp_path, songs):
    outside = tmp_path / "outside"
    outside.mkdir()
    other = _make_song(outside, "external.song")
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(songs / "junction"),
                        str(outside)], check=True, capture_output=True)
    else:
        (songs / "junction").symlink_to(outside, target_is_directory=True)
        (songs / "link.song").symlink_to(other)
    result = batch.batch_apply(songs, tmp_path / "output", MIXER, dry_run=True)
    assert result["summary"]["total"] == 2


def test_batch_never_publishes_unverified_song(tmp_path, songs, monkeypatch):
    out = tmp_path / "out"

    def fail_crc(*args):
        return {"only_intended_changed": False}

    monkeypatch.setattr(batch.mcp_tools, "_verify", fail_crc)
    result = batch.batch_apply(songs, out, MIXER, recursive=False)
    assert result["summary"]["error"] == 1
    assert result["songs"][0]["reason"] == "CRC verification failed"
    assert not list(out.iterdir())


def _single(source, dest):
    return {**MIXER, "source": str(source), "dest": str(dest)}


def _batch(folder, output):
    return {"type": "batch", "folder": str(folder), "out_dir": str(output), "operation": MIXER}


def test_job_run_oldest_records_steps_and_does_not_rerun(tmp_path, songs):
    queue = tmp_path / "queue"
    first = jobs.job_submit(queue, [_batch(songs, tmp_path / "out")])
    second = jobs.job_submit(queue, [_single(songs / "b.SONG", tmp_path / "one.song")])
    assert first["state"] == "queued"
    result = jobs.job_run(queue)
    assert result["job_id"] == first["job_id"] and result["state"] == "done"
    assert result["results"][0]["summary"]["applied"] == 2
    assert [row["state"] for row in jobs.job_status(queue)["jobs"]] == ["done", "queued"]
    path = queue / f"{first['job_id']}.json"
    content = path.read_bytes()
    assert jobs.job_run(queue, first["job_id"]) == result
    assert path.read_bytes() == content
    assert jobs.job_run(queue)["job_id"] == second["job_id"]
    assert jobs.job_run(queue)["state"] == "idle"


def test_job_cancel_queued_and_validate_id(tmp_path, songs):
    queue = tmp_path / "queue"
    out = tmp_path / "one.song"
    step = _single(songs / "b.SONG", out)
    with pytest.raises(ValueError, match="step type"):
        jobs.job_submit(queue, [step, {"type": "arbitrary"}])
    with pytest.raises(ValueError, match="channel selector"):
        jobs.job_submit(queue, [{**step, "settings": [{"gain": 0.25}]}])
    assert not queue.exists()
    for action in (jobs.job_status, jobs.job_run, jobs.job_cancel):
        for invalid in ("../bad", r"..\bad", "a" * 32 + ".json"):
            with pytest.raises(ValueError, match="job_id"):
                action(queue, invalid)
    job_id = jobs.job_submit(queue, [step])["job_id"]
    assert jobs.job_cancel(queue, job_id)["state"] == "cancelled"
    assert jobs.job_run(queue, job_id)["state"] == "cancelled"
    assert not out.exists()


def test_job_cancel_running_at_song_boundary(tmp_path, songs, monkeypatch):
    queue, output = tmp_path / "queue", tmp_path / "out"
    job_id = jobs.job_submit(queue, [_batch(songs, output)])["job_id"]
    entered, resume = Event(), Event()
    results = []
    original = batch._apply_song

    def slow_apply(*args):
        entered.set()
        assert resume.wait(10)
        return original(*args)

    monkeypatch.setattr(batch, "_apply_song", slow_apply)
    thread = Thread(target=lambda: results.append(jobs.job_run(queue, job_id)))
    thread.start()
    try:
        assert entered.wait(10)
        status = jobs.job_status(queue, job_id)
        assert status["state"] == "running" and not status["interrupted"]
        assert jobs.job_run(queue, job_id)["state"] == "running"
        assert jobs.job_cancel(queue, job_id)["cancel_requested"]
    finally:
        resume.set()
        thread.join(10)
    assert results[0]["state"] == "cancelled"
    assert results[0]["results"][0]["summary"]["applied"] == 1
    assert len(list(output.rglob("*.SONG"))) == 1
    assert not (output / "nested").exists()


def test_job_resume_checkpoint_and_existing_output(tmp_path, songs):
    queue = tmp_path / "queue"
    source = songs / "b.SONG"
    first, second = tmp_path / "first.song", tmp_path / "second.song"
    steps = [_single(source, first), _batch(songs, tmp_path / "batch"), _single(source, second)]
    job_id = jobs.job_submit(queue, steps)["job_id"]
    path = queue / f"{job_id}.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["state"] = "running"
    stored["results"] = [{"index": 0, "type": "mixer", "status": "done"}]
    path.write_text(json.dumps(stored), encoding="utf-8")
    output = tmp_path / "batch" / "b_batch.SONG"
    output.parent.mkdir()
    output.write_bytes(b"pre-existing")
    assert jobs.job_status(queue, job_id)["interrupted"]
    assert jobs.job_run(queue)["state"] == "idle"
    result = jobs.job_run(queue, job_id)
    assert result["state"] == "done" and result["summary"]["completed"] == 3
    assert result["results"][0] == stored["results"][0]
    assert not first.exists() and second.exists()
    assert result["results"][1]["summary"]["skipped"] == 1
    assert output.read_bytes() == b"pre-existing"


def test_job_cli_status_run_and_failure(tmp_path, songs):
    queue = tmp_path / "queue"
    base = [sys.executable, "-m", "songfile.cli"]
    source = songs / "b.SONG"
    out = tmp_path / "one.song"
    job_id = jobs.job_submit(queue, [_single(source, out)])["job_id"]

    def cli(command, *args, exit_code=0):
        proc = subprocess.run([*base, command, str(queue), *args], capture_output=True, text=True)
        assert proc.returncode == exit_code, proc.stderr
        return json.loads(proc.stdout)

    assert cli("job-status", job_id)["state"] == "queued"
    assert cli("job-run")["state"] == "done"
    assert cli("job-status")["jobs"][0]["state"] == "done"
    before, after = _crc_map(source), _crc_map(out)
    assert before.keys() == after.keys()
    assert [name for name in before if before[name] != after[name]] == [MIXER_XML]
    bad = jobs.job_submit(queue, [_single(songs / "missing.song", tmp_path / "bad.song")])
    assert cli("job-run", bad["job_id"], exit_code=1)["state"] == "failed"
