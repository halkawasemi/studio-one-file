"""Allowlisted batch operations using the verified single-song writers."""

import ntpath
import os
import stat
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from . import mcp_tools, recipe

_MIXER_SELECTORS = ({"index"}, {"label"}, {"kind", "name"})
_MIXER_VALUES = {"gain", "gain_db", "pan", "mute", "solo"}


def _path(value, name):
    if not isinstance(value, (str, Path)) or not os.fspath(value) or "\0" in os.fspath(value):
        raise ValueError(f"{name} must be a nonempty path")
    return Path(os.path.abspath(value))


def _linked(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _operation(operation):
    if not isinstance(operation, dict):
        raise ValueError("operation must be an object")
    kind = operation.get("type")
    if kind == "recipe" and operation.keys() <= {"type", "recipe_dir", "force"}:
        directory = _path(operation.get("recipe_dir"), "recipe_dir")
        force = operation.get("force", False)
        if type(force) is not bool:
            raise ValueError("force must be a boolean")
        return {"type": kind, "recipe_dir": str(directory), "force": force}
    if kind == "mixer" and operation.keys() <= {"type", "settings"}:
        settings = operation.get("settings")
        if not isinstance(settings, list) or not settings:
            raise ValueError("settings must be a nonempty list of mixer objects")
        for setting in settings:
            if not isinstance(setting, dict):
                raise ValueError("each mixer setting must be an object")
            keys = setting.keys()
            if keys - _MIXER_VALUES not in _MIXER_SELECTORS or not keys & _MIXER_VALUES:
                raise ValueError("a mixer setting requires one channel selector and mixer values")
        return {"type": kind, "settings": settings}
    raise ValueError("operation must be recipe or mixer with supported arguments")


def _batch_args(folder, out_dir, operation, recursive=True, dry_run=False,
                max_files=100, suffix="_batch"):
    if type(recursive) is not bool or type(dry_run) is not bool:
        raise ValueError("recursive and dry_run must be booleans")
    if type(max_files) is not int or max_files < 1:
        raise ValueError("max_files must be a positive integer")
    if not isinstance(suffix, str) or any(
        char in '<>:"/\\|?*' or ord(char) < 32 for char in suffix
    ):
        raise ValueError("suffix must not contain path separators or invalid filename characters")
    base, output = _path(folder, "folder"), _path(out_dir, "out_dir")
    resolved_base, resolved_output = base.resolve(), output.resolve()
    if resolved_base.is_relative_to(resolved_output) or resolved_output.is_relative_to(resolved_base):
        raise ValueError("input and output folders must be separate and must not overlap")
    return {"folder": str(base), "out_dir": str(output), "operation": _operation(operation),
            "recursive": recursive, "dry_run": dry_run, "max_files": max_files, "suffix": suffix}


def _raise_scan_error(error):
    raise error


def _songs(folder, recursive):
    songs = []
    for directory, dirs, files in os.walk(folder, onerror=_raise_scan_error):
        parent = Path(directory)
        dirs[:] = [name for name in dirs if recursive and not _linked(parent / name)]
        for name in files:
            path = parent / name
            if path.suffix.lower() == ".song" and not _linked(path) and path.is_file():
                songs.append(path.relative_to(folder))
    return sorted(songs, key=Path.as_posix)


def _check_output(output, dest):
    if any(_linked(parent) for parent in (dest, *dest.parents)):
        raise ValueError("output path contains a symbolic link or reparse point")
    if not dest.resolve().is_relative_to(output):
        raise ValueError("output path resolves outside out_dir")
    if any(not parent.is_dir() for parent in dest.parents if parent.exists()):
        raise ValueError("an output parent is not a directory")
    reserved = getattr(ntpath, "isreserved", None)
    if (reserved(dest.name) if reserved else PureWindowsPath(dest.name).is_reserved()):
        raise ValueError("output filename is reserved on Windows")


def _perform(source, dest, operation, dry_run):
    if operation["type"] == "recipe":
        return recipe.apply_recipe(source, dest, operation["recipe_dir"],
                                   dry_run=dry_run, force=operation["force"])
    return mcp_tools.set_mixer(source, dest, operation["settings"], dry_run=dry_run)


def _apply_song(source, dest, operation, dry_run):
    row = {"source": str(source), "dest": str(dest)}
    try:
        if source.resolve() == dest.resolve():
            raise ValueError("refusing to overwrite the source .song")
        if os.path.lexists(dest):
            return {**row, "status": "skipped", "reason": "destination already exists"}
        if dry_run:
            return {**row, "status": "applied", "result": _perform(source, dest, operation, True)}

        dest.parent.mkdir(parents=True, exist_ok=True)
        # Publish only a complete, verified song. Linking is atomic and fails
        # if a competing writer has already created the destination.
        with TemporaryDirectory(prefix=".song-batch-", dir=dest.parent) as stage:
            staged = Path(stage) / "output.tmp"
            details = _perform(source, staged, operation, False)
            verification = details.get("verification") or details["verified"]
            if not verification["only_intended_changed"]:
                return {**row, "status": "error", "reason": "CRC verification failed",
                        "verification": verification}
            try:
                os.link(staged, dest)
            except FileExistsError:
                return {**row, "status": "skipped", "reason": "destination already exists"}

        result = {"verification": verification}
        if operation["type"] == "recipe":
            result.update(applied=len(details["applied"]), skipped=len(details["skipped"]))
        else:
            result.update(applied=len(details["applied"]), warnings=details["warnings"])
        return {**row, "status": "applied", "result": result}
    except Exception as error:
        return {**row, "status": "error", "reason": f"{type(error).__name__}: {error}",
                "error_type": type(error).__name__}


def batch_apply(folder, out_dir, operation, recursive=True, dry_run=False,
                max_files=100, suffix="_batch", *, _cancelled=None):
    """Plan or apply one recipe or mixer operation to a sorted folder inventory."""
    args = _batch_args(folder, out_dir, operation, recursive, dry_run, max_files, suffix)
    folder, output = Path(args["folder"]), Path(args["out_dir"])
    if _linked(folder) or not folder.is_dir():
        raise ValueError("folder must be a directory without a symbolic link or reparse point")
    _check_output(output, output)
    if output.exists() and not output.is_dir():
        raise ValueError("out_dir must be a directory")
    source_root = folder.resolve()
    songs = _songs(folder, recursive)
    summary = {"total": len(songs), "applied": 0, "skipped": 0, "error": 0}
    result = {"dry_run": dry_run, "summary": summary, "songs": [], "cancelled": False}
    if len(songs) > max_files:
        return {**result, "error": f"found {len(songs)} songs, exceeding max_files={max_files}"}
    for relative in songs:
        if _cancelled is not None and _cancelled():
            result["cancelled"] = True
            break
        source = folder / relative
        dest = output / relative.with_name(f"{relative.stem}{suffix}{relative.suffix}")
        try:
            _check_output(output, dest)
            if _linked(source) or not source.resolve().is_relative_to(source_root):
                raise ValueError("source resolves outside folder")
            row = _apply_song(source, dest, args["operation"], dry_run)
        except (OSError, ValueError, RuntimeError) as error:
            row = {"source": str(source), "dest": str(dest), "status": "error",
                   "reason": str(error)}
        result["songs"].append(row)
        summary[row["status"]] += 1
    return result
