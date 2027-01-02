from __future__ import annotations

import hashlib
import glob
import fcntl
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import time
import sys
import tempfile
import uuid
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable
from urllib.parse import quote

import requests
import yaml

from .errors import ConfigError
from .fullchip import file_sha256, json_dump, load_chip_request
from .lvs import load_lvs_config, resolve_json_variables, resolve_project_data


LVS_REPOSITORY = "https://github.com/d-m-bailey/extra_be_checks.git"
LVS_BRANCH = "wafer.space-run1"
RAW_ROOT = "https://raw.githubusercontent.com"
LFS_BATCH_ROOT = "https://github.com"
LFS_VERSION = "https://git-lfs.github.com/spec/v1"
DEPRECATED_SOURCE_KEY = "LVS_SPICE_FILES_TO_FIX"
SOURCE_KEYS = ("LVS_SPICE_FILES", "LVS_VERILOG_FILES")
PROJECT_CELL_PATTERN_KEYS = (
    "EXTRACT_FLATGLOB", "EXTRACT_CREATE_SUBCUT", "EXTRACT_ABSTRACT",
    "LVS_FLATTEN", "LVS_NOFLATTEN",
)
LIST_KEYS = (
    *PROJECT_CELL_PATTERN_KEYS, "LVS_IGNORE", *SOURCE_KEYS,
)
VARIABLE_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


@dataclass(frozen=True)
class Repository:
    team: str
    name: str


class RepositoryRevision(str):
    """A resolved Git revision carrying its committer timestamp."""

    commit_date: str

    def __new__(cls, revision: str, commit_date: str):
        value = str.__new__(cls, revision)
        value.commit_date = commit_date
        return value


def _as_list(value: Any, key: str) -> list[str]:
    if value is None:
        return []
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
        raise ConfigError(f"{key} must be a string or list of strings")
    return [item.strip() for item in values if item.strip()]


def _reject_deprecated_sources(config: dict[str, Any]) -> None:
    if _as_list(config.get(DEPRECATED_SOURCE_KEY), DEPRECATED_SOURCE_KEY):
        raise ConfigError(
            f"{DEPRECATED_SOURCE_KEY} is deprecated and must be empty"
        )


def _nonempty_setting(value: Any) -> bool:
    """Return whether a project setting carries meaningful configuration."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _rewrite_project_root(value: Any, team_upper: str) -> Any:
    """Rewrite project-root variables without interpreting non-source settings."""
    if isinstance(value, str):
        return value.replace("${UPRJ_ROOT}", f"${{{team_upper}_ROOT}}").replace(
            "$UPRJ_ROOT", f"${team_upper}_ROOT"
        )
    if isinstance(value, list):
        return [_rewrite_project_root(item, team_upper) for item in value]
    if isinstance(value, dict):
        return {key: _rewrite_project_root(item, team_upper) for key, item in value.items()}
    return value


def _rewrite_project_layout_file(
    value: Any, config: dict[str, Any], team_upper: str,
) -> Any:
    """Make a participant-relative LAYOUT_FILE explicit in a derived config."""
    if not isinstance(value, str):
        return _rewrite_project_root(value, team_upper)
    resolved = resolve_json_variables(config).get("LAYOUT_FILE", value)
    if not isinstance(resolved, str):
        return _rewrite_project_root(value, team_upper)
    candidate = resolved.strip().replace("${UPRJ_ROOT}", "$UPRJ_ROOT")
    if candidate.startswith("./") or (
        candidate and not candidate.startswith(("/", "$"))
    ):
        candidate = "$UPRJ_ROOT/" + candidate.removeprefix("./")
    if not candidate.startswith("$UPRJ_ROOT/"):
        return _rewrite_project_root(value, team_upper)
    relative = candidate.removeprefix("$UPRJ_ROOT/")
    if VARIABLE_RE.search(relative):
        raise ConfigError(
            f"unresolved variable in project LAYOUT_FILE: {value!r}"
        )
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or not relative:
        raise ConfigError(f"unsafe repository LAYOUT_FILE path: {value!r}")
    return f"${team_upper}_ROOT/{relative}"


def load_repo_list(path: Path) -> dict[str, Repository]:
    result: dict[str, Repository] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) != 2:
            raise ConfigError(f"{path}:{lineno}: expected '<team> <owner/repository>'")
        team, repo = fields
        key = team.casefold()
        if key in result:
            raise ConfigError(f"{path}:{lineno}: duplicate team mapping for {team}")
        if repo == "???" or repo.count("/") != 1:
            raise ConfigError(f"{path}:{lineno}: invalid repository for {team}: {repo}")
        result[key] = Repository(team, repo)
    return result


def _raw_url(repo: str, ref: str, path: str) -> str:
    encoded_path = "/".join(quote(part, safe="") for part in path.split("/"))
    return f"{RAW_ROOT}/{repo}/{quote(ref, safe='')}/{encoded_path}"


def _safe_repo_relative(value: str, context: str) -> str:
    value = value.strip()
    for prefix in ("$UPRJ_ROOT/", "${UPRJ_ROOT}/"):
        if value.startswith(prefix):
            value = value.removeprefix(prefix)
            break
    while value.startswith("./"):
        value = value[2:]
    path = PurePosixPath(value)
    if (not value or value in {"$UPRJ_ROOT", "${UPRJ_ROOT}"}
            or VARIABLE_RE.search(value) or path.is_absolute()
            or ".." in path.parts):
        raise ConfigError(f"unsafe repository-relative {context}: {value!r}")
    return path.as_posix()


def _lfs_pointer(data: bytes) -> tuple[str, int] | None:
    try:
        lines = data.decode("ascii").splitlines()
    except UnicodeDecodeError:
        return None
    if not lines or lines[0].strip() != f"version {LFS_VERSION}":
        return None
    oid = size = None
    for line in lines[1:]:
        if line.startswith("oid sha256:"):
            oid = line.removeprefix("oid sha256:").strip().lower()
        elif line.startswith("size "):
            raw_size = line.removeprefix("size ").strip()
            size = int(raw_size) if raw_size.isdigit() else None
    if oid is None or not re.fullmatch(r"[0-9a-f]{64}", oid) or size is None:
        raise ConfigError("invalid Git LFS pointer")
    return oid, size


def _download_lfs(session: requests.Session, repo: str, ref: str, oid: str, size: int) -> bytes:
    response = session.post(
        f"{LFS_BATCH_ROOT}/{repo}.git/info/lfs/objects/batch",
        headers={"Accept": "application/vnd.git-lfs+json", "Content-Type": "application/vnd.git-lfs+json"},
        json={"operation": "download", "transfers": ["basic"], "ref": {"name": f"refs/heads/{ref}"},
              "objects": [{"oid": oid, "size": size}], "hash_algo": "sha256"},
        timeout=60,
    )
    response.raise_for_status()
    objects = response.json().get("objects", [])
    obj = next((item for item in objects if item.get("oid") == oid), None)
    if obj is None or "error" in obj:
        raise ConfigError(f"Git LFS did not provide object {oid}")
    action = obj.get("actions", {}).get("download", {})
    if not action.get("href"):
        raise ConfigError(f"Git LFS did not provide a download URL for {oid}")
    download = requests.get(action["href"], headers=action.get("header", {}), timeout=(30, 300))
    download.raise_for_status()
    data = download.content
    if len(data) != size or hashlib.sha256(data).hexdigest() != oid:
        raise ConfigError(f"Git LFS verification failed for {oid}")
    return data


class RepositoryFileNotFound(ConfigError):
    """A requested repository file does not exist at the selected revision."""


def get_repo_file(session: requests.Session, repo: str, ref: str, path: str) -> bytes:
    response = session.get(_raw_url(repo, ref, path), timeout=60)
    if response.status_code == 404:
        raise RepositoryFileNotFound(f"{path} not found in {repo}@{ref}")
    response.raise_for_status()
    pointer = _lfs_pointer(response.content)
    return response.content if pointer is None else _download_lfs(session, repo, ref, *pointer)


def _remote_git(argv, context):
    """Retry transient transport failures and retain Git's actual diagnostic."""
    for attempt in range(1, 4):
        try:
            return subprocess.run(argv, text=True, check=True, capture_output=True)
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or '').strip()
            lowered = detail.lower()
            permanent = any(value in lowered for value in (
                'repository not found', 'authentication failed', 'could not read username',
                'permission denied', "couldn't find remote ref", 'remote branch not found'))
            transient = any(value in lowered for value in (
                'rpc failed', 'http/2', 'http2', 'http/3', 'early eof', 'timed out', 'timeout',
                'connection', 'could not resolve', 'temporary failure', 'remote end hung up',
                'unexpected disconnect', 'tls', 'ssl', '429', '500', '502', '503', '504'))
            if permanent or not transient or attempt == 3:
                raise ConfigError(f'{context}: git failed ({exc.returncode}) after {attempt} '
                                  f'attempt(s): {detail or "no diagnostic from git"}') from exc
            delay = attempt
            print(f'WARNING: {context}: git attempt {attempt}/3 failed: {detail}; '
                  f'retrying in {delay}s', file=sys.stderr, flush=True)
            time.sleep(delay)


def resolve_repo_revision(repo: str, ref: str) -> str:
    # Git's ls-remote protocol exposes the branch-tip SHA but not its commit
    # timestamp. Fetch only the tip commit metadata into a temporary repository
    # so both values can be obtained without using a hosting-service API.
    with tempfile.TemporaryDirectory(prefix="chipathon-revision-") as temporary:
        subprocess.run(
            ["git", "init", "--quiet", temporary],
            text=True, check=True, capture_output=True,
        )
        _remote_git(
            [
                "git", "-C", temporary, "fetch", "--quiet", "--depth=1",
                "--filter=tree:0", "--no-tags", f"https://github.com/{repo}.git",
                f"refs/heads/{ref}",
            ],
            f'fetching {repo}@{ref}',
        )
        revision = subprocess.run(
            ["git", "-C", temporary, "rev-parse", "FETCH_HEAD"],
            text=True, check=True, capture_output=True,
        ).stdout.strip().lower()
        commit_date = subprocess.run(
            ["git", "-C", temporary, "show", "-s", "--format=%cI", "FETCH_HEAD"],
            text=True, check=True, capture_output=True,
        ).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or not commit_date:
        raise ConfigError(f"cannot resolve repository revision metadata for {repo}@{ref}")
    return RepositoryRevision(revision, commit_date)


def resolve_default_branch(repo: str) -> str:
    result = _remote_git(
        ["git", "ls-remote", "--symref", f"https://github.com/{repo}.git", "HEAD"],
        f'resolving default branch for {repo}',
    )
    for line in result.stdout.splitlines():
        match = re.fullmatch(r"ref:\s+refs/heads/(\S+)\s+HEAD", line)
        if match:
            return match.group(1)
    raise ConfigError(f"cannot determine default branch for {repo}")


def relative_includes(data: bytes) -> list[str]:
    text = data.decode("utf-8", errors="replace")
    includes = []
    patterns = (
        r"(?im)^\s*\.include\s+['\"]?([^\s'\"]+)",
        r"(?m)^\s*`include\s+\"([^\"]+)\"",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            value = match.group(1)
            if not value.startswith(("/", "$")):
                includes.append(value)
    return includes


def _verilog_without_comments_or_strings(text: str) -> str:
    return re.sub(
        r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"',
        lambda match: "\n" * match.group(0).count("\n"),
        text,
        flags=re.S,
    )


def source_quality_flags(
    data: bytes, *, spice: bool, standard_cell_library: str | None = None,
) -> list[dict[str, str]]:
    """Return advisory source-quality findings for one downloaded LVS input."""
    text = data.decode("utf-8", errors="replace")
    if spice:
        first_line = text.splitlines()[0] if text.splitlines() else ""
        if re.search(r"(?i)\bcreated\s+from\b.*\.ext(?:\s|$)", first_line):
            return [{
                "code": "layout_extracted_spice",
                "message": "SPICE first line identifies a layout netlist created from an .ext file",
            }]
        return []

    clean = _verilog_without_comments_or_strings(text)
    flags: list[dict[str, str]] = []
    if re.search(r"(?i)\balways(?:_comb|_ff|_latch)?\b", clean):
        flags.append({
            "code": "verilog_always",
            "message": "Verilog contains an always statement and is not purely structural",
        })
    simple_net = re.compile(
        r"(?:[A-Za-z_$][\w$]*|\\\S+)(?:\s*\[[^\]]+\])*\Z"
    )
    for match in re.finditer(r"(?is)\bassign\s+(.+?);", clean):
        statement = match.group(1).strip()
        if "=" not in statement:
            continue
        _lhs, rhs = statement.split("=", 1)
        if not simple_net.fullmatch(rhs.strip()):
            flags.append({
                "code": "verilog_nontrivial_assign",
                "message": "Verilog contains a non-trivial continuous assignment",
            })
            break
    if standard_cell_library:
        cell_prefix = re.escape(standard_cell_library) + r"__"
        instance = re.compile(
            rf"(?is)(?<![\w$])(?P<cell>{cell_prefix}[A-Za-z_$][\w$]*)\s*"
            rf"(?:#\s*\(.*?\)\s*)?"
            rf"(?P<instance>[A-Za-z_$][\w$]*)(?:\s*\[[^]]+\])?\s*"
            rf"\((?P<connections>.*?)\)\s*;"
        )
        for match in instance.finditer(clean):
            connections = match.group("connections")
            has_vdd = bool(re.search(r"(?i)(?<![\w$])\.VDD\s*\(", connections))
            has_vss = bool(re.search(r"(?i)(?<![\w$])\.VSS\s*\(", connections))
            if has_vdd and has_vss:
                continue
            missing = [name for name, present in (("VDD", has_vdd), ("VSS", has_vss)) if not present]
            flags.append({
                "code": "verilog_unpowered_standard_cell",
                "message": (
                    f"standard-cell instance {match.group('instance')} "
                    f"({match.group('cell')}) has no explicit "
                    + " and ".join(missing)
                    + " port connection"
                ),
            })
    return flags


def _repo_path(value: str, config: dict[str, Any]) -> str | None:
    resolved = resolve_json_variables(config)
    # Source files supplied by the PDK/LVS installation are not participant downloads.
    raw = value.strip()
    value = raw.replace("${UPRJ_ROOT}", "$UPRJ_ROOT")
    # Resolve project-defined variables while retaining UPRJ_ROOT.
    candidate = None
    for key in SOURCE_KEYS:
        for original, final in zip(_as_list(config.get(key), key), _as_list(resolved.get(key), key)):
            if original == raw:
                candidate = final.replace("${UPRJ_ROOT}", "$UPRJ_ROOT")
                break
    candidate = (candidate or value).replace("${UPRJ_ROOT}", "$UPRJ_ROOT")
    if candidate.startswith("./") or (candidate and not candidate.startswith(("/", "$"))):
        candidate = "$UPRJ_ROOT/" + candidate.removeprefix("./")
    if "$UPRJ_ROOT" not in candidate:
        return None
    if not candidate.startswith("$UPRJ_ROOT/") or VARIABLE_RE.search(candidate.removeprefix("$UPRJ_ROOT/")):
        raise ConfigError(f"project source path must resolve below $UPRJ_ROOT: {raw}")
    relative = candidate.removeprefix("$UPRJ_ROOT/")
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or not relative:
        raise ConfigError(f"unsafe repository source path: {raw}")
    if any(char in relative for char in "*?["):
        raise ConfigError(f"repository source path may not use globbing: {raw}")
    return relative


def _recreate_data_root(data_root: Path) -> None:
    if data_root.exists():
        resolved_root = data_root.resolve()
        if resolved_root == Path(resolved_root.anchor) or resolved_root == Path.cwd().resolve():
            raise ConfigError(f"refusing to remove unsafe data root {data_root}")
        if data_root.is_symlink() or not data_root.is_dir():
            raise ConfigError(f"data root must be a real directory: {data_root}")
        retired = data_root.with_name(
            f".{data_root.name}.chipathon-remove-{uuid.uuid4().hex}"
        )
        os.replace(data_root, retired)
        try:
            shutil.rmtree(retired)
        except BaseException:
            # Restore the original directory if deletion did not complete and
            # the requested path is still available.
            if retired.exists() and not data_root.exists():
                os.replace(retired, data_root)
            raise
    data_root.mkdir(parents=True)


def _download_project(
    session: requests.Session, repo: Repository, data_root: Path,
    report_fields: dict[str, Any] | None = None,
    *, resolved_revision: str | None = None, branch: str = "main",
) -> dict[str, Any]:
    report_fields = report_fields if report_fields is not None else {}
    team_root = data_root / repo.team
    print(f"[{repo.team}] locating {repo.name}:info.yaml", flush=True)
    if resolved_revision is None:
        try:
            get_repo_file(session, repo.name, branch, "info.yaml")
        except ConfigError:
            branch = resolve_default_branch(repo.name)
            if branch == "main":
                raise
            get_repo_file(session, repo.name, branch, "info.yaml")
        resolved_revision = resolve_repo_revision(repo.name, branch)
    revision = str(resolved_revision)
    commit_date = getattr(resolved_revision, "commit_date", "unknown")
    report_fields["ref"] = branch
    report_fields["commit_date"] = commit_date

    print(f"[{repo.team}] downloading {repo.name}@{revision}:info.yaml -> {team_root / 'info.yaml'}", flush=True)
    info_data = get_repo_file(session, repo.name, revision, "info.yaml")
    team_root.mkdir(parents=True, exist_ok=True)
    (team_root / "info.yaml").write_bytes(info_data)
    try:
        info = yaml.safe_load(info_data)
    except yaml.YAMLError as exc:
        raise ConfigError(f"malformed info.yaml: {exc}") from exc
    if not isinstance(info, dict):
        raise ConfigError("info.yaml top level is not a mapping")

    project = info.get("project")
    if not isinstance(project, dict):
        raise ConfigError("info.yaml project must be a mapping")

    report_fields["export_control"] = "none"
    lvs_entry = project.get("lvs_config")
    if isinstance(lvs_entry, str) and lvs_entry.strip():
        report_fields["lvs_config"] = "NOT FOUND: " + lvs_entry.strip()

    export_control = None
    if "export_control" in project:
        export_reference = project["export_control"]
        report_fields["export_control"] = "invalid: " + str(export_reference)
        if not isinstance(export_reference, str) or not export_reference.strip():
            raise ConfigError(
                "info.yaml project.export_control must be a nonempty "
                "repository-relative path"
            )
        export_reference = _safe_repo_relative(
            export_reference, "project.export_control"
        )
        report_fields["export_control"] = "NOT FOUND: " + export_reference
        export_path = (
            data_root / "export_control"
            / f"{repo.team}_{PurePosixPath(export_reference).name}"
        )
        print(
            f"[{repo.team}] downloading {repo.name}@{revision}:"
            f"{export_reference} -> {export_path}",
            flush=True,
        )
        try:
            export_data = get_repo_file(
                session, repo.name, revision, export_reference
            )
        except RepositoryFileNotFound:
            print(
                f"[{repo.team}] WARNING: export_control document not found: {export_reference}",
                file=sys.stderr,
            )
        else:
            export_path.parent.mkdir(parents=True, exist_ok=True)
            export_path.write_bytes(export_data)
            report_fields["export_control"] = str(export_path.resolve())
            export_control = {
                "repository_path": export_reference,
                "local_path": str(export_path),
                "size": len(export_data),
                "sha256": hashlib.sha256(export_data).hexdigest(),
            }

    lvs_reference = project.get("lvs_config")
    if not isinstance(lvs_reference, str) or not lvs_reference.strip():
        raise ConfigError("info.yaml has no project.lvs_config")
    lvs_reference = _safe_repo_relative(lvs_reference, "project.lvs_config")
    lvs_path = team_root / lvs_reference
    print(f"[{repo.team}] downloading {repo.name}@{revision}:{lvs_reference} -> {lvs_path}", flush=True)
    lvs_data = get_repo_file(session, repo.name, revision, lvs_reference)
    lvs_path.parent.mkdir(parents=True, exist_ok=True)
    lvs_path.write_bytes(lvs_data)
    report_fields["lvs_config"] = str(lvs_path.resolve())
    try:
        config = json.loads(lvs_data)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"malformed lvs_config.json: {exc}") from exc
    if not isinstance(config, dict):
        raise ConfigError("lvs_config.json top level is not a JSON object")
    _reject_deprecated_sources(config)

    downloaded_paths: set[str] = set()
    missing_paths: set[str] = set()
    source_files: list[dict[str, Any]] = []
    source_warnings: list[dict[str, str]] = []
    report_fields["source_warnings"] = source_warnings

    def download_source(relative: str, *, spice: bool) -> None:
        if relative in downloaded_paths or relative in missing_paths:
            return
        destination = team_root / relative
        print(f"[{repo.team}] downloading {repo.name}@{revision}:{relative} -> {destination}", flush=True)
        try:
            data = get_repo_file(session, repo.name, revision, relative)
        except RepositoryFileNotFound:
            missing_paths.add(relative)
            print(f"[{repo.team}] WARNING: optional LVS source not found: {relative}", file=sys.stderr)
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        downloaded_paths.add(relative)
        library = config.get("STD_CELL_LIBRARY")
        flags = source_quality_flags(
            data,
            spice=spice,
            standard_cell_library=(
                library.strip() if isinstance(library, str) and library.strip()
                else None
            ),
        )
        source_files.append({
            "repository_path": relative, "local_path": str(destination),
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "flags": flags,
        })
        for flag in flags:
            warning = {
                "repository_path": relative,
                "code": flag["code"],
                "message": flag["message"],
            }
            source_warnings.append(warning)
        _print_source_warnings(repo.team, relative, flags)
        if spice:
            pattern = r'''(?im)^\s*\.(?:include|inc)\s+(?:"([^"]+)"|'([^']+)'|([^\s]+))'''
            for match in re.finditer(pattern, data.decode("utf-8", errors="replace")):
                included = next(group for group in match.groups() if group is not None)
                if included.startswith(("$UPRJ_ROOT/", "${UPRJ_ROOT}/")):
                    child = _safe_repo_relative(included, f"include in {relative}")
                elif included.startswith(("/", "$")):
                    continue
                else:
                    child = _safe_repo_relative(
                        posixpath.normpath(posixpath.join(posixpath.dirname(relative), included)),
                        f"include in {relative}",
                    )
                download_source(child, spice=True)
        elif relative_includes(data):
            raise ConfigError(
                f"{relative} contains unsupported relative include(s): "
                + ", ".join(relative_includes(data))
            )

    for key in SOURCE_KEYS:
        for value in _as_list(config.get(key), key):
            relative = _repo_path(value, config)
            if relative is None or relative in downloaded_paths:
                continue
            download_source(relative, spice=key == "LVS_SPICE_FILES")

    layout = resolve_json_variables(config).get("LAYOUT_FILE")
    if not isinstance(layout, str):
        raise ConfigError("invalid LAYOUT_FILE")
    layout = layout.replace("${UPRJ_ROOT}", "$UPRJ_ROOT")
    if layout.startswith("./") or (layout and not layout.startswith(("/", "$"))):
        layout = "$UPRJ_ROOT/" + layout.removeprefix("./")
    if not layout.startswith("$UPRJ_ROOT/"):
        raise ConfigError("LAYOUT_FILE must be repository-relative or begin with $UPRJ_ROOT/")
    layout_relative = _safe_repo_relative(
        layout.removeprefix("$UPRJ_ROOT/"), "LAYOUT_FILE"
    )
    layout_path = team_root / layout_relative
    print(f"[{repo.team}] downloading {repo.name}@{revision}:{layout_relative} -> {layout_path}", flush=True)
    gds_data = get_repo_file(session, repo.name, revision, layout_relative)
    layout_path.parent.mkdir(parents=True, exist_ok=True)
    layout_path.write_bytes(gds_data)
    return {
        "team": repo.team, "repository": repo.name, "ref": branch,
        "revision": revision, "commit_date": commit_date,
        "top_layout": resolve_json_variables(config).get("TOP_LAYOUT", ""),
        "info": {"repository_path": "info.yaml",
                 "local_path": str(team_root / "info.yaml"),
                 "size": len(info_data),
                 "sha256": hashlib.sha256(info_data).hexdigest()},
        "export_control": export_control,
        "export_control_status": report_fields["export_control"],
        "lvs_config": {"repository_path": lvs_reference,
                       "local_path": str(lvs_path), "size": len(lvs_data),
                       "sha256": hashlib.sha256(lvs_data).hexdigest()},
        "source_files": sorted(source_files, key=lambda item: item["repository_path"]),
        "source_warnings": source_warnings,
        "layout_file": {"repository_path": layout_relative,
                        "local_path": str(layout_path), "size": len(gds_data),
                        "sha256": hashlib.sha256(gds_data).hexdigest()},
    }



def _print_source_warnings(team, relative, flags):
    project_log = getattr(sys.stderr, 'project_log', None)
    if project_log is not None:
        for flag in flags:
            print(f"[{team}] WARNING: {relative}: {flag['message']}",
                  file=project_log, flush=True)
    if flags:
        suffix = ' ...' if len(flags) > 1 else ''
        print(f"[{team}] WARNING: {relative}: {flags[0]['message']}{suffix}",
              file=getattr(sys.stderr, 'console', sys.stderr), flush=True)


class _ProjectDownloadStream:
    def __init__(self, console, project_log):
        self.console = console
        self.project_log = project_log

    def write(self, text):
        self.project_log.write(text)
        return self.console.write(text)

    def flush(self):
        self.project_log.flush()
        self.console.flush()


def _download_with_log(session, repo, data_root, report_fields, **kwargs):
    log_path = data_root / '.download_logs' / f'{repo.team}.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open('w', encoding='utf-8') as log:
        with redirect_stdout(_ProjectDownloadStream(sys.stdout, log)), redirect_stderr(_ProjectDownloadStream(sys.stderr, log)):
            try:
                return _download_project(session, repo, data_root, report_fields, **kwargs)
            except Exception as exc:
                print(f'[{repo.team}] ERROR: {exc}', file=log, flush=True)
                raise


def download_projects(
    repo_list: Path, data_root: Path, *, assume_yes: bool = False,
    input_fn=input, session: requests.Session | None = None,
    start_callback: Callable[[], None] | None = None,
    incremental: bool = False,
) -> dict[str, Any]:
    repositories = tuple(load_repo_list(repo_list).values())
    if not repositories:
        raise ConfigError(f"{repo_list}: no project repositories")
    if incremental:
        resolved = data_root.resolve()
        if data_root.is_symlink() or resolved == Path(resolved.anchor) or resolved == Path.cwd().resolve() or (data_root.exists() and not data_root.is_dir()):
            raise ConfigError(f"unsafe incremental data root: {data_root}")
    previous = {}
    if incremental and (data_root / "download_manifest.json").exists():
        previous = {p["team"]: p for p in json.loads(
            (data_root / "download_manifest.json").read_text()
        )["projects"]}
    if data_root.exists() and not assume_yes and not incremental:
        prompt = f"Remove and recreate the complete data directory?\n  {data_root}\nType 'yes' to continue: "
        if input_fn(prompt).strip().casefold() != "yes":
            raise ConfigError("data-directory removal declined; download aborted")
    if start_callback is not None:
        start_callback()
    if not incremental:
        _recreate_data_root(data_root)
    data_root.mkdir(parents=True, exist_ok=True)
    session = session or requests.Session()
    session.headers.update({"User-Agent": "chipathon-2026-fullchip-lvs"})
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        session.headers["Authorization"] = f"Bearer {token}"
    projects = []
    failures = []
    for repo in repositories:
        team_root = data_root / repo.team
        failed_root = data_root / f"{repo.team}_failed"
        report_fields = {"export_control": "unknown", "lvs_config": "unknown"}
        try:
            if incremental:
                cached = previous.get(repo.team)
                branch = resolve_default_branch(repo.name)
                resolved_revision = resolve_repo_revision(repo.name, branch)
                revision = str(resolved_revision)
                def intact(value):
                    if isinstance(value, dict):
                        if "local_path" in value and "sha256" in value:
                            path = Path(value["local_path"])
                            return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == value["sha256"]
                        return all(intact(v) for v in value.values())
                    if isinstance(value, list):
                        return all(intact(v) for v in value)
                    return True
                if (cached and cached["repository"] == repo.name
                        and cached["revision"] == revision and intact(cached)):
                    projects.append(cached)
                    continue
                # Retain prior candidates rather than deleting them during refresh.
                for old in (team_root, failed_root):
                    if old.exists():
                        archive = data_root / ".history" / str(time.time_ns()) / old.name
                        archive.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(old, archive)
            projects.append(_download_with_log(
                session, repo, data_root, report_fields,
                **({"resolved_revision": resolved_revision, "branch": branch} if incremental else {}),
            ))
        except (ConfigError, OSError, requests.RequestException,
                subprocess.CalledProcessError, ValueError) as exc:
            message = str(exc)
            disposition = (
                f"preserving partial data as {failed_root}"
                if team_root.exists()
                else "no project directory was created"
            )
            print(f"[{repo.team}] ERROR: {message}; {disposition}",
                  file=sys.stderr, flush=True)
            if team_root.exists():
                if failed_root.exists():
                    raise ConfigError(
                        f"cannot preserve failed project because destination exists: "
                        f"{failed_root}"
                    )
                os.replace(team_root, failed_root)
                lvs_report = report_fields["lvs_config"]
                if lvs_report.startswith(str(team_root.resolve()) + os.sep):
                    report_fields["lvs_config"] = str(
                        failed_root.resolve() / Path(lvs_report).relative_to(team_root.resolve())
                    )
            export_root = data_root / "export_control"
            prefix = f"{repo.team}_"
            retained_export_control = sorted(
                str(candidate)
                for candidate in export_root.iterdir()
                if candidate.is_file() and candidate.name.startswith(prefix)
            ) if export_root.is_dir() else []
            failures.append({
                "team": repo.team,
                "repository": repo.name,
                "error": message,
                "failed_path": str(failed_root) if failed_root.exists() else None,
                "retained_export_control": retained_export_control,
                "info": {"local_path": str(failed_root / "info.yaml")}
                if (failed_root / "info.yaml").is_file() else None,
                "report_fields": report_fields,
            })
    return {
        "schema_version": 1, "repo_list": str(repo_list),
        "data_root": str(data_root.resolve()),
        "status": "partial" if failures else "complete",
        "projects": projects, "failures": failures,
        "repository_order": [repo.team for repo in repositories],
    }


def ensure_lvs_root(path: Path) -> str:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with (path.parent / f'.{path.name}.update.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _update_lvs_root(path)


def _update_lvs_root(path: Path) -> str:
    path = path.resolve()
    print(f"Updating extra_be_checks: {path} ({LVS_BRANCH})", flush=True)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", "--branch", LVS_BRANCH, LVS_REPOSITORY, str(path)], check=True)
    if not (path / ".git").exists():
        raise ConfigError(f"LVS_ROOT is not a Git checkout: {path}")
    remote = subprocess.run(["git", "-C", str(path), "config", "--get", "remote.origin.url"], check=True, text=True, capture_output=True).stdout.strip()
    branch = subprocess.run(["git", "-C", str(path), "branch", "--show-current"], check=True, text=True, capture_output=True).stdout.strip()
    normalized_remote = remote.rstrip("/").removesuffix(".git").replace("git@github.com:", "https://github.com/")
    if not normalized_remote.endswith("github.com/d-m-bailey/extra_be_checks"):
        raise ConfigError(f"LVS_ROOT has unexpected origin {remote!r}: {path}")
    if branch != LVS_BRANCH:
        raise ConfigError(f"LVS_ROOT must use branch {LVS_BRANCH}, found {branch or 'detached HEAD'}")
    subprocess.run(["git", "-C", str(path), "pull", "--ff-only", "origin", LVS_BRANCH], check=True)
    revision = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], check=True, text=True, capture_output=True).stdout.strip()
    print(f"extra_be_checks revision: {revision}", flush=True)
    return revision


def _rewrite_source(value: str, config: dict[str, Any], team: str, team_root: Path) -> str:
    relative = _repo_path(value, config)
    if relative is None:
        return value
    local = team_root / relative
    if not local.is_file():
        raise ConfigError(f"{team}: downloaded source file is missing: {local}")
    return f"${team.upper()}_ROOT/{relative}"


def _prepare_external_sram_sources(value, config, sources_dir, *, lvs_root, pdk_root, pdk,
                                   build_root):
    """Return converted external SRAM files for both standalone and chip configs."""
    resolved = resolve_json_variables(config)
    values = _as_list(config.get('LVS_SPICE_FILES'), 'LVS_SPICE_FILES')
    pattern = _as_list(resolved.get('LVS_SPICE_FILES'), 'LVS_SPICE_FILES')[values.index(value)]
    roots = {**os.environ, 'LVS_ROOT': str(lvs_root.resolve()),
             'PDK_ROOT': str(pdk_root.resolve()), 'PDK': pdk,
             'LVS_BUILD_ROOT': str(build_root.resolve())}
    pattern = VARIABLE_RE.sub(
        lambda match: roots.get(match.group(1) or match.group(2), match.group(0)), pattern)
    if 'gf180mcu_fd_ip_sram' not in pattern.lower():
        return []
    results = []
    for filename in sorted(glob.glob(str(Path(pattern).expanduser()))):
        source = Path(filename).resolve()
        if source.is_file():
            digest = hashlib.sha256(str(source).encode()).hexdigest()[:16]
            destination = sources_dir / 'libraries' / digest / source.name
            prepared, transformation = _prepare_lvs_source(source, destination)
            results.append((source, prepared, transformation))
    return results


def _namespace_project_flatglob(value: str, team: str) -> str:
    """Limit an ordinary project flatglob to its integrated cell namespace."""
    value = value.strip()
    prefix = f"{team.upper()}__"
    if value.startswith("*"):
        return value
    return prefix + value


def _project_cell_pattern_values(value: str, team: str) -> list[str]:
    """Emit a standalone pattern and its integrated project namespace form."""
    value = value.strip()
    if value.startswith("*"):
        return [value]
    return [value, _namespace_project_flatglob(value, team)]


def _flatten_project_lvs_config(
    config: dict[str, Any], config_path: Path, *, team: str, team_root: Path,
    lvs_root: Path, pdk_root: Path, pdk: str,
) -> dict[str, Any]:
    """Flatten ordered INCLUDE_CONFIGS into one self-contained project config."""
    flattened: dict[str, Any] = {}

    def resolve_active(value: Any, resolving: tuple[str, ...] = ()) -> Any:
        if isinstance(value, list):
            return [resolve_active(item, resolving) for item in value]
        if isinstance(value, dict):
            return {key: resolve_active(item, resolving) for key, item in value.items()}
        if not isinstance(value, str):
            return value

        def replace(match: re.Match[str]) -> str:
            name = match.group(1) or match.group(2)
            if name not in flattened:
                return match.group(0)
            if name in resolving:
                chain = " -> ".join((*resolving, name))
                raise ConfigError(f"{team}: cyclic scalar reference: {chain}")
            replacement = resolve_active(flattened[name], (*resolving, name))
            if isinstance(replacement, (list, dict)):
                raise ConfigError(
                    f"{team}: ${name} in included configuration refers to "
                    "a non-scalar value"
                )
            if replacement is None:
                return ""
            if isinstance(replacement, bool):
                return "true" if replacement else "false"
            return str(replacement)

        current = value
        for _ in range(100):
            updated = VARIABLE_RE.sub(replace, current)
            if updated == current:
                return current
            current = updated
        raise ConfigError(
            f"{team}: too many substitutions while flattening {value!r}"
        )

    def resolve_include(value: str, parent: Path) -> Path:
        roots = {
            "LVS_ROOT": str(lvs_root.resolve()),
            "PDK_ROOT": str(pdk_root.resolve()),
            "PDK": pdk,
            "UPRJ_ROOT": str(team_root.resolve()),
            f"{team.upper()}_ROOT": str(team_root.resolve()),
            "HOME": str(Path.home()),
        }

        def replace(match: re.Match[str]) -> str:
            name = match.group(1) or match.group(2)
            return roots.get(name, match.group(0))

        resolved = VARIABLE_RE.sub(replace, str(resolve_active(value)).strip())
        unresolved = [match.group(1) or match.group(2) for match in VARIABLE_RE.finditer(resolved)]
        if unresolved:
            raise ConfigError(
                f"{team}: unresolved variable(s) in included LVS configuration "
                f"{value!r}: {', '.join(sorted(set(unresolved)))}"
            )
        path = Path(resolved).expanduser()
        return path if path.is_absolute() else parent.parent / path

    def visit(current: dict[str, Any], path: Path, stack: tuple[Path, ...]) -> None:
        _reject_deprecated_sources(current)
        for key, value in current.items():
            if key == "INCLUDE_CONFIGS":
                for include_value in _as_list(
                    resolve_active(value), "INCLUDE_CONFIGS"
                ):
                    include_path = resolve_include(include_value, path).resolve()
                    if include_path in stack:
                        chain = " -> ".join(
                            str(item) for item in (*stack, include_path)
                        )
                        raise ConfigError(
                            f"{team}: cyclic INCLUDE_CONFIGS chain: {chain}"
                        )
                    included = load_lvs_config(include_path)
                    visit(included, include_path, (*stack, include_path))
                continue
            if isinstance(value, list):
                resolved = resolve_active(value)
                previous = flattened.get(key)
                if previous is None:
                    flattened[key] = list(resolved)
                elif isinstance(previous, list):
                    previous.extend(resolved)
                else:
                    raise ConfigError(
                        f"{team}: {key} changes from scalar to list while "
                        "flattening LVS configurations"
                    )
            else:
                flattened[key] = value

    root_path = config_path.resolve()
    visit(config, root_path, (root_path,))
    return flattened


def _source_definitions(path: Path) -> list[tuple[str, str]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    definitions = [(match.group(1), "verilog") for match in re.finditer(r"(?im)^\s*module\s+([\\A-Za-z_][\\\w$]*)", text)]
    definitions.extend((match.group(1), "spice") for match in re.finditer(r"(?im)^\s*\.subckt\s+(\S+)", text))
    definitions.extend((match.group(1), "model") for match in re.finditer(r"(?im)^\s*\.model\s+(\S+)", text))
    return definitions


def _split_verilog_list(value: str) -> list[str]:
    """Split a comma list without splitting inside packed dimensions."""
    result: list[str] = []
    start = 0
    depth = 0
    for index, character in enumerate(value):
        if character in "([{":
            depth += 1
        elif character in ")]}" and depth:
            depth -= 1
        elif character == "," and depth == 0:
            result.append(value[start:index].strip())
            start = index + 1
    result.append(value[start:].strip())
    return [item for item in result if item]


def _verilog_port_interface(
    text: str, module: str,
) -> list[tuple[str, str, bool, str]] | None:
    """Return (name, direction, signed, packed-range) for a module interface."""
    clean = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    match = re.search(rf"\bmodule\s+{re.escape(module)}\s*(?:#\s*\(.*?\)\s*)?\((.*?)\)\s*;", clean, re.S)
    if not match:
        return None
    header_names: list[str] = []
    interface: dict[str, tuple[str, bool, str]] = {}
    inherited: tuple[str, bool, str] | None = None
    ignored = {"input", "output", "inout", "wire", "tri", "reg", "logic",
               "signed", "unsigned", "supply0", "supply1"}

    for item in _split_verilog_list(match.group(1)):
        direction_match = re.match(r"^\s*(input|output|inout)\b", item, re.I)
        if direction_match:
            direction = direction_match.group(1).lower()
            signed = bool(re.search(r"\bsigned\b", item, re.I))
            packed = " ".join(re.findall(r"\[[^]]+\]", item))
            inherited = (direction, signed, packed)
        names = re.findall(r"[A-Za-z_][\w$]*", re.sub(r"\[[^]]+\]", " ", item))
        names = [name for name in names if name.lower() not in ignored]
        if names:
            name = names[-1]
            header_names.append(name)
            if inherited is not None:
                interface[name] = inherited

    # Traditional Verilog lists names in the header and declarations in the body.
    module_body = clean[match.end():]
    endmodule = re.search(r"\bendmodule\b", module_body, re.I)
    if endmodule:
        module_body = module_body[:endmodule.start()]
    for declaration in re.finditer(
        r"(?ims)^\s*(input|output|inout)\b(.*?);", module_body
    ):
        direction = declaration.group(1).lower()
        value = declaration.group(2)
        signed = bool(re.search(r"\bsigned\b", value, re.I))
        packed = " ".join(re.findall(r"\[[^]]+\]", value))
        for item in _split_verilog_list(value):
            names = re.findall(
                r"[A-Za-z_][\w$]*", re.sub(r"\[[^]]+\]", " ", item)
            )
            names = [name for name in names if name.lower() not in ignored]
            if names and names[-1] in header_names:
                interface[names[-1]] = (direction, signed, packed)

    missing = [name for name in header_names if name not in interface]
    if missing:
        raise ConfigError(
            f"{module}: cannot determine Verilog declaration for port(s): "
            + ", ".join(missing)
        )
    return [
        (name, interface[name][0], interface[name][1], interface[name][2])
        for name in header_names
    ]


def _verilog_ports(text: str, module: str) -> list[str] | None:
    interface = _verilog_port_interface(text, module)
    return None if interface is None else [item[0] for item in interface]


def _spice_ports(text: str, subckt: str) -> list[str] | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(
            rf"(?i)^\s*\.subckt\s+{re.escape(subckt)}(?:\s+(.*))?\s*$",
            line,
        )
        if match:
            value = match.group(1) or ""
            while index + 1 < len(lines) and lines[index + 1].lstrip().startswith("+"):
                index += 1
                value += " " + lines[index].lstrip()[1:]
            return value.split()
    return None


def _normalize_legacy_lvs_devices(text: str) -> tuple[str, dict[str, Any]]:
    """Convert the supported legacy Xschem device-instance syntax."""
    output: list[str] = []
    target_name = ""
    resistor_changes = 0
    resistor_subckts: list[str] = []
    metal_resistor_changes = 0
    metal_resistor_subckts: list[str] = []
    capacitor_changes = 0
    capacitor_subckts: list[str] = []
    mim_capacitor_changes = 0
    mim_capacitor_subckts: list[str] = []
    legacy_mim_updates = {model: {'instances_changed': 0, 'subcircuits_updated': []}
                          for model in ('mim_1p0fF', 'mim_2p0fF')}
    mosfet_changes = 0
    mosfet_subckts: list[str] = []
    resistor = re.compile(
        r"^(\s*)(R\S*)\s+(\S+)\s+(\S+)\s+(?:(\S+)\s+)?(ppolyf_u(?:_1k)?|rm[1-4])(?:\s+(.+?))?(\s*)$",
        re.IGNORECASE,
    )
    capacitor = re.compile(
        r"^(\s*)(C\S*)\s+(\S+)\s+(\S+)\s+(cap_nmos_03v3_b)(?:\s+(.+?))?(\s*)$",
        re.IGNORECASE,
    )
    mim_capacitor = re.compile(
        r"^(\s*)(C\S*)\s+(\S+)\s+(\S+)\s+(cap_mim_2f0fF)(?:\s+(.+?))?(\s*)$",
        re.IGNORECASE,
    )
    legacy_mim = re.compile(
        r"^(\s*)(C\S*)\s+(\S+)\s+(\S+)\s+\$\[mim_[12]p0fF\](?:\s+(.+?))?(\s*)$",
        re.IGNORECASE,
    )
    dimension = re.compile(
        r"(?i)(?<![\w])([wl])\s*=\s*(\{[^}]*\}|'[^']*'|\"[^\"]*\"|\S+)"
    )
    mosfet = re.compile(r"^(\s*)(M\S*)(\s+.*)$", re.IGNORECASE)
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        start = re.match(r"^\s*\.subckt\s+(\S+)", body, re.IGNORECASE)
        end = re.match(r"^\s*\.ends(?:\s|$)", body, re.IGNORECASE)
        if start:
            target_name = start.group(1)
        match = resistor.match(body)
        if match and (match.group(5) is not None or match.group(6).lower().startswith('rm')):
            parameters = match.group(7) or ""
            parameters = re.sub(
                r"(?i)(?<![\w])W(?=\s*=)", "r_width", parameters
            )
            parameters = re.sub(
                r"(?i)(?<![\w])L(?=\s*=)", "r_length", parameters
            )
            third_terminal = (' ' + match.group(5)) if match.group(5) is not None else ''
            parameter_text = f" {parameters}" if parameters else ""
            body = (
                f"{match.group(1)}X{match.group(2)} {match.group(3)} "
                f"{match.group(4)}{third_terminal} {match.group(6)}"
                f"{parameter_text}{match.group(8)}"
            )
            subckt_name = target_name or "<top-level>"
            if match.group(6).lower().startswith('rm'):
                metal_resistor_changes += 1
                if subckt_name not in metal_resistor_subckts:
                    metal_resistor_subckts.append(subckt_name)
            else:
                resistor_changes += 1
                if subckt_name not in resistor_subckts:
                    resistor_subckts.append(subckt_name)
        match = capacitor.match(body)
        if match:
            parameters = match.group(6) or ""
            parameters = re.sub(
                r"(?i)(?<![\w])W(?=\s*=)", "c_width", parameters
            )
            parameters = re.sub(
                r"(?i)(?<![\w])L(?=\s*=)", "c_length", parameters
            )
            body = (
                f"{match.group(1)}X{match.group(2)} {match.group(3)} "
                f"{match.group(4)} {match.group(5)}"
                f"{' ' + parameters if parameters else ''}{match.group(7)}"
            )
            capacitor_changes += 1
            subckt_name = target_name or "<top-level>"
            if subckt_name not in capacitor_subckts:
                capacitor_subckts.append(subckt_name)
        match = mim_capacitor.match(body)
        if match:
            parameters = match.group(6) or ""
            parameters = re.sub(
                r"(?i)(?<![\w])W(?=\s*=)", "c_width", parameters
            )
            parameters = re.sub(
                r"(?i)(?<![\w])L(?=\s*=)", "c_length", parameters
            )
            body = (
                f"{match.group(1)}X{match.group(2)} {match.group(3)} "
                f"{match.group(4)} {match.group(5)}"
                f"{' ' + parameters if parameters else ''}{match.group(7)}"
            )
            mim_capacitor_changes += 1
            subckt_name = target_name or "<top-level>"
            if subckt_name not in mim_capacitor_subckts:
                mim_capacitor_subckts.append(subckt_name)
        match = legacy_mim.match(body)
        if match:
            model = 'mim_2p0fF' if re.search(r'\$\[mim_2p0ff\]', body, re.I) else 'mim_1p0fF'
            parameters = (match.group(5) or "").rstrip().removesuffix('`').rstrip()
            dimensions = dimension.findall(parameters)
            converted = [f"{target}={value}" for key, target in
                         (("w", "c_width"), ("l", "c_length"))
                         for original, value in dimensions if original.casefold() == key]
            remaining = dimension.sub("", parameters).strip()
            if remaining:
                converted.append(remaining)
            parameter_text = " " + " ".join(converted) if converted else ""
            body = (f"{match.group(1)}X{match.group(2)} {match.group(3)} "
                    f"{match.group(4)} cap_mim_2f0_m4m5_noshield{parameter_text}{match.group(6)}")
            legacy_mim_updates[model]['instances_changed'] += 1
            subckt_name = target_name or "<top-level>"
            if subckt_name not in legacy_mim_updates[model]['subcircuits_updated']:
                legacy_mim_updates[model]['subcircuits_updated'].append(subckt_name)
        match = mosfet.match(body)
        if match:
            body = f"{match.group(1)}X{match.group(2)}{match.group(3)}"
            mosfet_changes += 1
            subckt_name = target_name or "<top-level>"
            if subckt_name not in mosfet_subckts:
                mosfet_subckts.append(subckt_name)
        output.append(body + ending)
        if end:
            target_name = ""
    return "".join(output), {
        "ppolyf_u": {
            "instances_changed": resistor_changes,
            "subcircuits_updated": resistor_subckts,
        },
        "rm_devices": {
            "instances_changed": metal_resistor_changes,
            "subcircuits_updated": metal_resistor_subckts,
        },
        "cap_nmos_03v3_b": {
            "instances_changed": capacitor_changes,
            "subcircuits_updated": capacitor_subckts,
        },
        "cap_mim_2f0fF": {
            "instances_changed": mim_capacitor_changes,
            "subcircuits_updated": mim_capacitor_subckts,
        },
        **legacy_mim_updates,
        "mosfet_instances": {
            "instances_changed": mosfet_changes,
            "subcircuits_updated": mosfet_subckts,
        },
    }


def _prepare_lvs_source(
    source: Path, destination: Path,
) -> tuple[Path, dict[str, Any] | None]:
    original = source.read_text(encoding="utf-8", errors="replace")
    normalized, updates = _normalize_legacy_lvs_devices(original)
    if ('gf180mcu_fd_ip_sram' in str(source).lower() or
            re.search(r'(?im)^\s*\.subckt\s+gf180mcu_fd_ip_sram\b|^\s*\.subckt\s+gf180mcu_fd_ip_sram__', original)):
        count = 0
        def replace_model(match):
            nonlocal count
            count += 1
            return match.group(1) + '_05v0'
        model = re.compile(r'(?<![\w])((?:gf180mcu_fd_pr__)?[np]fet)_06v0\b', re.I)
        lines = []
        for line in normalized.splitlines(keepends=True):
            if not line.lstrip().startswith(('*', '.')):
                # Preserve inline comments as well as full-line comments.
                code, separator, comment = line.partition('$')
                line = model.sub(replace_model, code) + separator + comment
            lines.append(line)
        normalized = ''.join(lines)
        updates['sram_06v0_to_05v0'] = {
            'instances_changed': count, 'subcircuits_updated': [],
        }
    changes = sum(item["instances_changed"] for item in updates.values())
    if not changes:
        return source, None
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(normalized, encoding="utf-8")
    for subckt in updates["ppolyf_u"]["subcircuits_updated"]:
        print(
            f"[LVS] updated ppolyf_u instances in subcircuit {subckt} in "
            f"{source} -> {destination}",
            flush=True,
        )
    for subckt in updates['rm_devices']['subcircuits_updated']:
        print(f'[LVS] updated rm1-rm4 instances in subcircuit {subckt} in '
              f'{source} -> {destination}', flush=True)
    for subckt in updates["cap_nmos_03v3_b"]["subcircuits_updated"]:
        print(
            f"[LVS] updated cap_nmos_03v3_b instances in subcircuit {subckt} "
            f"in {source} -> {destination}",
            flush=True,
        )
    for subckt in updates["cap_mim_2f0fF"]["subcircuits_updated"]:
        print(
            f"[LVS] updated cap_mim_2f0fF instances in subcircuit {subckt} "
            f"in {source} -> {destination}",
            flush=True,
        )
    for model in ('mim_1p0fF', 'mim_2p0fF'):
        for subckt in updates[model]['subcircuits_updated']:
            print(f"[LVS] updated {model} instances in subcircuit {subckt} "
                  f"in {source} -> {destination}", flush=True)
    for subckt in updates["mosfet_instances"]["subcircuits_updated"]:
        print(
            f"[LVS] updated M-prefixed instances in subcircuit {subckt} in "
            f"{source} -> {destination}",
            flush=True,
        )
    if updates.get('sram_06v0_to_05v0', {}).get('instances_changed'):
        print(f'[LVS] updated SRAM 06v0 models to 05v0 in {source} -> {destination}', flush=True)
    return destination, {
        "kind": "legacy_xschem_device_syntax",
        "source": str(source.resolve()),
        "generated": str(destination.resolve()),
        "instances_changed": changes,
        "updates": updates,
        "source_sha256": file_sha256(source),
        "generated_sha256": file_sha256(destination),
    }


def _write_wrapper(path: Path, integrated: str, source: str, source_files: Iterable[Path]) -> str:
    matches = []
    for source_file in source_files:
        text = source_file.read_text(encoding="utf-8", errors="replace")
        interface = _verilog_port_interface(text, source)
        if interface is not None:
            matches.append(("verilog", interface, source_file))
        ports = _spice_ports(text, source)
        if ports is not None:
            matches.append(("spice", ports, source_file))
    if len(matches) != 1:
        raise ConfigError(f"{source}: expected exactly one source top definition, found {len(matches)}")
    language, interface, _ = matches[0]
    if language == "verilog":
        path = path.with_suffix(".v")
        ports = [item[0] for item in interface]
        connections = ",\n    ".join(f".{port}({port})" for port in ports)
        declarations = []
        for port, direction, signed, packed in interface:
            modifiers = " signed" if signed else ""
            dimension = f" {packed}" if packed else ""
            declarations.append(f"  {direction}{modifiers}{dimension} {port};")
        path.write_text(
            f"module {integrated} (\n  " + ",\n  ".join(ports) + "\n);\n"
            + "\n".join(declarations)
            + f"\n  {source} wrapped_project (\n    {connections}\n  );\nendmodule\n",
            encoding="utf-8",
        )
    else:
        ports = interface
        path = path.with_suffix(".spice")
        path.write_text(f".subckt {integrated} {' '.join(ports)}\nXwrapped_project {' '.join(ports)} {source}\n.ends {integrated}\n", encoding="utf-8")
    return str(path)


def generate_lvs_configs(
    integration_yaml: Path, data_root: Path, integrated_root: Path,
    output_root: Path, lvs_root: Path, pdk_root: Path, pdk: str,
    *, base_chip: Path | None = None,
) -> dict[str, Any]:
    chip = load_chip_request(integration_yaml, base_chip_override=base_chip)
    io_config = lvs_root / "tech" / pdk / "lvs_config.chipathon_io.json"
    if not io_config.is_file():
        raise ConfigError(f"missing required I/O LVS configuration: {io_config}")
    placement_path = integrated_root / f"{chip.name}_placement_manifest.json"
    placement = json.loads(placement_path.read_text(encoding="utf-8"))
    placement_by_team = {item["team"].casefold(): item for item in placement.get("projects", [])}
    output_root.mkdir(parents=True, exist_ok=True)
    configs_dir, wrappers_dir = output_root / "configs", output_root / "wrappers"
    sources_dir = output_root / "sources"
    configs_dir.mkdir(exist_ok=True)
    wrappers_dir.mkdir(exist_ok=True)
    project_configs, definitions, wrappers = [], {}, []
    source_transformations: list[dict[str, Any]] = []
    all_spice, all_verilog = [], []
    project_top_cells: list[str] = []
    participant_sources: set[Path] = set()
    standard_libraries = set()
    home = Path.home().resolve()

    def portable_path(path: Path) -> str:
        path = path.resolve()
        try:
            return f"$HOME/{path.relative_to(home).as_posix()}"
        except ValueError:
            return str(path)

    for request in chip.projects:
        team, team_upper = request.team, request.team.upper()
        _info_path, lvs_path, _gds_path = resolve_project_data(data_root, team)
        team_root = data_root / team
        downloaded_config = load_lvs_config(lvs_path)
        original = _flatten_project_lvs_config(
            downloaded_config, lvs_path, team=team, team_root=team_root,
            lvs_root=lvs_root, pdk_root=pdk_root, pdk=pdk,
        )
        library = original.get("STD_CELL_LIBRARY")
        if isinstance(library, str) and library:
            standard_libraries.add(library)
        # Preserve standalone project settings so this generated configuration
        # can also drive project extraction. The including chip configuration
        # is parsed first and writes its own scalar values after its includes,
        # so its top-level source/layout selection remains authoritative.
        root_key = f"{team_upper}_ROOT"
        fragment: dict[str, Any] = {root_key: portable_path(team_root)}
        fragment.update({
            key: (
                _rewrite_project_layout_file(value, original, team_upper)
                if key == "LAYOUT_FILE"
                else _rewrite_project_root(value, team_upper)
            )
            for key, value in original.items()
            if key != root_key and _nonempty_setting(value)
        })
        local_sources: list[Path] = []
        for key in LIST_KEYS:
            values = _as_list(original.get(key), key)
            rewritten = []
            for value in values:
                if not value.strip():
                    continue
                new_value = (
                    _rewrite_source(value, original, team, team_root)
                    if key in SOURCE_KEYS else value
                )
                expanded_values = (
                    _project_cell_pattern_values(new_value, team)
                    if key in PROJECT_CELL_PATTERN_KEYS else [new_value]
                )
                if key == 'LVS_SPICE_FILES' and not new_value.startswith(f'${team_upper}_ROOT/'):
                    external_sources = _prepare_external_sram_sources(
                        value, original, sources_dir, lvs_root=lvs_root, pdk_root=pdk_root,
                        pdk=pdk, build_root=output_root)
                    if external_sources:
                        expanded_values = []
                        for source, prepared, transformation in external_sources:
                            participant_sources.update((source, prepared.resolve()))
                            if transformation is not None:
                                source_transformations.append({'team': team, **transformation})
                                expanded_values.append('$LVS_BUILD_ROOT/' + prepared.relative_to(output_root).as_posix())
                            else:
                                expanded_values.append(str(prepared))

                for new_value in expanded_values:
                    if key == "LVS_SPICE_FILES" and new_value.startswith(f"${team_upper}_ROOT/"):
                        relative = new_value.split("/", 1)[1]
                        original_source = team_root / relative
                        _prepared_source, transformation = _prepare_lvs_source(
                            original_source, sources_dir / team / relative,
                        )
                        participant_sources.add(original_source.resolve())
                        if transformation is not None:
                            source_transformations.append({"team": team, **transformation})
                            new_value = (
                                f"$LVS_BUILD_ROOT/sources/{team}/"
                                f"{PurePosixPath(relative).as_posix()}"
                            )
                    if new_value not in rewritten:
                        rewritten.append(new_value)
                    if key in SOURCE_KEYS:
                        if new_value.startswith(f"${team_upper}_ROOT/"):
                            local_sources.append(team_root / new_value.split("/", 1)[1])
                        elif (new_value.startswith("$LVS_BUILD_ROOT/") and
                              not new_value.startswith("$LVS_BUILD_ROOT/sources/libraries/")):
                            local_sources.append(output_root / new_value.split("/", 1)[1])
            if rewritten:
                fragment[key] = rewritten
            else:
                fragment.pop(key, None)
        project_config = configs_dir / f"{team}_lvs_config.json"
        json_dump(project_config, fragment)
        project_configs.append(project_config.resolve())
        participant_sources.update(path.resolve() for path in local_sources)
        for source_file in local_sources:
            for name, kind in _source_definitions(source_file):
                definitions.setdefault(name, []).append((team, str(source_file), kind))
        details = placement_by_team.get(team.casefold())
        if details is None:
            raise ConfigError(f"{team}: missing from placement manifest {placement_path}")
        source_top, integrated_top = details.get("source_top"), details.get("integrated_top")
        if not isinstance(source_top, str) or not isinstance(integrated_top, str):
            raise ConfigError(f"{team}: placement manifest has invalid top-cell names")
        if integrated_top not in project_top_cells:
            project_top_cells.append(integrated_top)
        top_definitions = [
            (kind, source_file) for source_file in local_sources
            for name, kind in _source_definitions(source_file) if name == source_top
        ]
        if len(top_definitions) != 1:
            raise ConfigError(f"{team}: expected exactly one source definition for {source_top}, found {len(top_definitions)}")
        if source_top != integrated_top:
            try:
                wrapper = Path(_write_wrapper(
                    wrappers_dir / team, integrated_top, source_top,
                    local_sources,
                ))
            except ConfigError as exc:
                raise ConfigError(f"{team}: {exc}") from exc
            wrappers.append({"team": team, "source_top": source_top, "integrated_top": integrated_top,
                             "path": str(wrapper), "sha256": file_sha256(wrapper)})
            (all_verilog if wrapper.suffix == ".v" else all_spice).append(str(wrapper.resolve()))
    conflicts = []
    standard_prefixes = tuple(f"{name}__" for name in standard_libraries)
    for name, owners in definitions.items():
        teams = {owner[0].casefold() for owner in owners}
        if len(teams) > 1 and not name.startswith(standard_prefixes):
            conflicts.append({"name": name, "definitions": owners})
    if conflicts:
        summary = "; ".join(f"{item['name']}: {', '.join(sorted({d[0] for d in item['definitions']}))}" for item in conflicts)
        raise ConfigError(f"cross-project source definition conflicts: {summary}")
    ring_v = (integrated_root / f"{chip.name}_padring.v").resolve()
    top_v = (integrated_root / f"{chip.name}.v").resolve()
    layout = (integrated_root / f"{chip.name}.gds").resolve()
    for required in (ring_v, top_v, layout):
        if not required.is_file():
            raise ConfigError(f"missing integrated LVS input: {required}")
    # Keep an authoritative configuration per integrated chip. A single
    # integrated output directory can contain several chips, so using only
    # integrated_root/lvs_config.json would overwrite the preceding chip.
    top_config = output_root / f"{chip.name}_lvs_config.json"
    build_var = "$LVS_BUILD_ROOT"
    def local_source(path: str) -> str:
        source = Path(path).resolve()
        try:
            return f"{build_var}/{source.relative_to(output_root.resolve()).as_posix()}"
        except ValueError:
            return str(source)
    data = {
        "INCLUDE_CONFIGS": [
            "$LVS_ROOT/tech/$PDK/lvs_config.chipathon_io.json",
            *[f"{build_var}/configs/{path.name}" for path in project_configs],
        ],
        "TOP_SOURCE": chip.name, "TOP_LAYOUT": f"{chip.name}_lvs",
        "EXTRACT_FLATGLOB": [""],
        "EXTRACT_ABSTRACT": [""],
        "LVS_FLATTEN": [""],
        "LVS_NOFLATTEN": project_top_cells,
        "LVS_IGNORE": [""],
        "LAYOUT_FILE": f"{portable_path(integrated_root)}/$TOP_SOURCE.gds",
        "LVS_SPICE_FILES": [local_source(path) for path in all_spice],
        "LVS_VERILOG_FILES": [
            *[local_source(path) for path in all_verilog],
            portable_path(ring_v),
            f"{portable_path(integrated_root)}/$TOP_SOURCE.v",
        ],
    }
    json_dump(top_config, data)
    home_root = home
    environment = {
        "LVS_ROOT": str(lvs_root.resolve()), "PDK_ROOT": str(pdk_root.resolve()), "PDK": pdk,
        "WORK_ROOT": str(home_root / "work" / chip.name),
        "LOG_ROOT": str(home_root / "logs" / chip.name),
        "SIGNOFF_ROOT": str(home_root / "signoff" / chip.name),
        "INTEGRATION_ROOT": str(integrated_root.resolve()),
        "LVS_BUILD_ROOT": str(output_root.resolve()),
    }
    env_path = output_root / f"{chip.name}_lvs.env"
    env_path.write_text(render_environment(environment), encoding="utf-8")
    manifest = {
        "schema_version": 1, "chip_name": chip.name, "top_config": str(top_config),
        "io_config": str(io_config), "project_configs": [str(path) for path in project_configs],
        "wrappers": wrappers, "standard_cell_libraries": sorted(standard_libraries),
        "source_transformations": source_transformations,
        "source_name_conflicts": conflicts,
        "environment_file": str(env_path), "environment": environment,
        "hashes": {
            str(path): file_sha256(path)
            for path in (
                io_config, top_config, env_path, *project_configs,
                *sorted(participant_sources | {path.resolve() for path in (
                    *[Path(value) for value in all_spice],
                    *[Path(value) for value in all_verilog],
                )}, key=str),
                ring_v, top_v, layout,
            )
        },
    }
    json_dump(output_root / f"{chip.name}_lvs_manifest.json", manifest)
    return manifest


def render_environment(environment: dict[str, str]) -> str:
    home = Path.home().resolve()
    home_keys = {"WORK_ROOT", "LOG_ROOT", "SIGNOFF_ROOT"}
    lines = ["# Generated by chipathon2026 integration; do not edit.\n"]
    for key, value in environment.items():
        rendered = shlex.quote(value)
        if key in home_keys:
            try:
                relative = Path(value).resolve().relative_to(home)
            except ValueError:
                pass
            else:
                rendered = f'"$HOME/{relative.as_posix()}"'
        lines.append(f"export {key}={rendered}\n")
    return "".join(lines)


def _top_merge_short_groups(output: str, top_layout: str) -> list[list[str]]:
    """Return unique port groups reported for the extracted top cell."""
    lines = output.splitlines()
    groups: list[list[str]] = []
    collecting = False
    for line in lines:
        stripped = line.strip()
        if stripped == top_layout:
            collecting = True
            continue
        if not collecting:
            continue
        if not stripped:
            break
        ports = re.findall(r'"([^"]+)"', line)
        if not ports:
            break
        unique = list(dict.fromkeys(ports))
        if len(unique) > 1:
            groups.append(unique)
    return groups


def _repair_extracted_top_netlist(
    ext_dir: Path, top_layout: str, groups: list[list[str]],
) -> dict[str, Any]:
    netlist = ext_dir / f"{top_layout}.layout.spice"
    original = ext_dir / f"{top_layout}.org.layout.spice"
    extraction = ext_dir / f"{top_layout}.ext"
    if not extraction.is_file() and extraction.with_suffix(".ext.gz").is_file():
        extraction = extraction.with_suffix(".ext.gz")
    for required in (netlist, extraction):
        if not required.is_file():
            raise ConfigError(f"missing extracted LVS file: {required}")

    # A missing backup means this is the first repair. If extraction is newer
    # than an existing backup, run_extract produced a fresh netlist and the
    # pristine backup must be replaced. Otherwise this is a repeated repair:
    # restore the pristine netlist before applying the edits again.
    if (
        not original.is_file()
        or extraction.stat().st_mtime_ns > original.stat().st_mtime_ns
    ):
        shutil.copy2(netlist, original)
        action = "backed_up"
    else:
        shutil.copy2(original, netlist)
        action = "restored"

    lines = netlist.read_text(encoding="utf-8").splitlines()
    subckt_start = None
    header_end = None
    top_ports: list[str] = []
    for index, line in enumerate(lines):
        fields = line.split()
        if len(fields) >= 2 and fields[0].casefold() == ".subckt" and fields[1].strip('"') == top_layout:
            subckt_start = index
            top_ports.extend(field.strip('"') for field in fields[2:])
            header_end = index + 1
            while header_end < len(lines) and lines[header_end].lstrip().startswith("+"):
                top_ports.extend(
                    field.strip('"') for field in lines[header_end].lstrip()[1:].split()
                )
                header_end += 1
            break
    if subckt_start is None or header_end is None:
        raise ConfigError(f"extracted netlist has no .subckt {top_layout}: {netlist}")

    subckt_end = next(
        (
            index for index in range(header_end, len(lines))
            if lines[index].split() and lines[index].split()[0].casefold() == ".ends"
        ),
        None,
    )
    if subckt_end is None:
        raise ConfigError(f"extracted netlist has no .ends for {top_layout}: {netlist}")

    existing_ports = set(top_ports)
    added_ports: list[str] = []
    resistors: list[tuple[str, str]] = []
    for group in groups:
        anchor = next((port for port in group if port in existing_ports), None)
        if anchor is None:
            raise ConfigError(
                "cannot repair extracted top short group because none of its ports "
                f"remain in the .subckt header: {', '.join(group)}"
            )
        for port in group:
            if port in existing_ports:
                continue
            existing_ports.add(port)
            added_ports.append(port)
            resistors.append((port, anchor))

    if added_ports:
        lines.insert(header_end, "+ " + " ".join(added_ports))
        subckt_end += 1

    used_resistor_numbers = {
        int(match.group(1))
        for line in lines[subckt_start:subckt_end]
        for match in [re.match(r"^\s*[Rr](\d+)\b", line)]
        if match
    }
    next_resistor = 0
    resistor_lines = []
    for port, anchor in resistors:
        while next_resistor in used_resistor_numbers:
            next_resistor += 1
        resistor_lines.append(f"R{next_resistor} {port} {anchor} 0.000000")
        used_resistor_numbers.add(next_resistor)
        next_resistor += 1
    if resistor_lines:
        lines[subckt_end:subckt_end] = resistor_lines

    netlist.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "backup_action": action,
        "netlist": str(netlist),
        "backup": str(original),
        "added_ports": added_ports,
        "added_resistors": resistor_lines,
        "short_groups": groups,
    }


def _runtime_layout_path(config: dict[str, Any], environment: dict[str, str]) -> Path:
    resolved = resolve_json_variables(config)
    value = resolved.get("LAYOUT_FILE")
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("generated LVS configuration has invalid LAYOUT_FILE")

    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name in environment:
            return environment[name]
        raise ConfigError(f"unresolved runtime variable ${name} in LAYOUT_FILE")

    return Path(VARIABLE_RE.sub(replace, value)).expanduser().resolve()


def _extraction_artifacts_complete(ext_dir: Path, top_layout: str) -> tuple[bool, str]:
    netlist = ext_dir / f"{top_layout}.layout.spice"
    extraction = ext_dir / f"{top_layout}.ext"
    if not extraction.is_file():
        extraction = ext_dir / f"{top_layout}.ext.gz"
    if not netlist.is_file():
        return False, f"missing {netlist}"
    if not extraction.is_file():
        return False, f"missing {ext_dir / (top_layout + '.ext')}"
    if netlist.stat().st_size == 0 or extraction.stat().st_size == 0:
        return False, "empty extracted netlist or .ext file"
    text = netlist.read_text(encoding="utf-8", errors="replace")
    subckt = re.search(
        rf"(?im)^\s*\.subckt\s+\"?{re.escape(top_layout)}\"?(?:\s|$)", text
    )
    ends = re.search(
        rf"(?im)^\s*\.ends(?:\s+\"?{re.escape(top_layout)}\"?)?\s*$", text
    )
    if subckt is None or ends is None or subckt.start() >= ends.start():
        return False, f"incomplete top-level .subckt/.ends in {netlist}"
    return True, "complete"


def project_layout_netlist(config: Path, work_root: Path) -> Path:
    data = resolve_json_variables(load_lvs_config(config))
    top = data.get('TOP_LAYOUT')
    if not isinstance(top, str) or not top or '$' in top or '/' in top or top in ('.', '..'):
        raise ConfigError(f'project LVS configuration has invalid TOP_LAYOUT: {config}')
    return work_root / 'ext' / f'{top}.layout.spice'


def run_project_lvs(config: Path, lvs_root: Path, work_root: Path, log_root: Path,
                    signoff_root: Path, pdk_root: Path, pdk: str, *,
                    environment: dict[str, str] | None = None) -> int:
    """Standalone participant LVS: native extraction/comparison, then diagnostics."""
    effective = {'LVS_ROOT': str(lvs_root.resolve()), 'WORK_ROOT': str(work_root.resolve()),
                 'LOG_ROOT': str(log_root.resolve()), 'SIGNOFF_ROOT': str(signoff_root.resolve()),
                 'PDK_ROOT': str(pdk_root.resolve()), 'PDK': pdk}
    if environment:
        for key, value in effective.items():
            if environment.get(key) != value:
                raise ConfigError(f'project LVS environment disagrees for {key}')
    env = {**os.environ, **(environment or {}), **effective}
    for directory in (work_root, log_root, signoff_root):
        directory.mkdir(parents=True, exist_ok=True)
    preflight = subprocess.run([str(lvs_root / 'set_lvs_env.py'), '-c', str(config.resolve())],
                               env=env, text=True, capture_output=True)
    if preflight.stdout:
        print(preflight.stdout, end='')
    if preflight.stderr:
        print(preflight.stderr, end='', file=sys.stderr)
    if preflight.returncode:
        return preflight.returncode
    netlist = project_layout_netlist(config, work_root)
    config_data = load_lvs_config(config)
    if config_data.get('LAYOUT_FILE') and netlist.is_file():
        layout = _runtime_layout_path(config_data, env)
        if layout.is_file() and layout.stat().st_mtime_ns > netlist.stat().st_mtime_ns:
            netlist.unlink()
            print(f'Layout is newer than project extraction: {layout}; invalidated {netlist}', flush=True)
    # Native hierarchy checks must inspect the current layout on every actual invocation.
    (work_root / 'layout.cells').unlink(missing_ok=True)
    missing_netlist = not netlist.is_file() or netlist.stat().st_size == 0
    if missing_netlist:
        (work_root / 'layout.cells').unlink(missing_ok=True)
        print(f'Project extraction missing or empty: {netlist}; rerunning full extraction', flush=True)
        extraction = subprocess.run([str(lvs_root / 'run_extract'), str(config.resolve())],
                                    env={**env, 'EXT_DIR': str((work_root / 'ext').resolve()),
                                         'CIFIN_STYLE': '', 'EXTRACT_STYLE': ''})
        if extraction.returncode:
            return extraction.returncode
        if not netlist.is_file() or netlist.stat().st_size == 0:
            raise ConfigError(f'project extraction did not produce a nonempty netlist: {netlist}')
    argv = [str(lvs_root / 'run_full_lvs')]
    if missing_netlist:
        argv.append('--noextract')
    result = subprocess.run([*argv, str(config.resolve())], env=env)
    # Always collect extraction diagnostics after a completed LVS invocation,
    # including when comparison failed. Do not rewrite the extracted netlist.
    check = subprocess.run([str(lvs_root / 'check_extraction'), str((work_root / 'ext').resolve())], env=env)
    return result.returncode or check.returncode


def run_lvs(config: Path, lvs_root: Path, work_root: Path, log_root: Path, signoff_root: Path,
            pdk_root: Path, pdk: str, *, environment: dict[str, str] | None = None,
            skip_extraction: bool = False, force_extraction: bool = False) -> int:
    if skip_extraction and force_extraction:
        raise ConfigError("--skip-extraction and --force-extraction are mutually exclusive")
    env = os.environ.copy()
    effective = {"LVS_ROOT": str(lvs_root.resolve()), "WORK_ROOT": str(work_root.resolve()),
                "LOG_ROOT": str(log_root.resolve()), "SIGNOFF_ROOT": str(signoff_root.resolve()),
                "PDK_ROOT": str(pdk_root.resolve()), "PDK": pdk}
    if environment:
        for key, expected in effective.items():
            if environment.get(key) != expected:
                raise ConfigError(
                    f"generated LVS environment {key}={environment.get(key)!r} "
                    f"does not match requested value {expected!r}"
                )
        effective.update(environment)
    env.update(effective)
    for directory in (work_root, log_root, signoff_root):
        directory.mkdir(parents=True, exist_ok=True)
    preflight = subprocess.run(
        [str(lvs_root / "set_lvs_env.py"), "-c", str(config.resolve())],
        env=env, text=True, capture_output=True,
    )
    if preflight.returncode:
        raise ConfigError(f"LVS environment preflight failed: {preflight.stderr.strip()}")
    layout_cells = work_root / "layout.cells"
    if layout_cells.exists():
        layout_cells.unlink()
        print(f"Removed stale hierarchy list: {layout_cells}")
    config_data = load_lvs_config(config)
    top_layout = config_data.get("TOP_LAYOUT")
    if not isinstance(top_layout, str) or not top_layout:
        raise ConfigError(f"generated LVS configuration has invalid TOP_LAYOUT: {config}")
    ext_dir = work_root / "ext"
    layout_file = _runtime_layout_path(config_data, {**env, **effective})
    if not layout_file.is_file():
        raise ConfigError(f"integrated layout file not found: {layout_file}")
    complete, completeness_reason = _extraction_artifacts_complete(ext_dir, top_layout)
    extracted_netlist = ext_dir / f"{top_layout}.layout.spice"
    if not complete:
        run_extraction = True
        if skip_extraction:
            print(
                "WARNING: --skip-extraction ignored because extraction output is "
                f"missing or incomplete: {completeness_reason}",
                file=sys.stderr,
            )
    elif extracted_netlist.stat().st_mtime_ns < layout_file.stat().st_mtime_ns:
        run_extraction = not skip_extraction
        if skip_extraction:
            print(
                "WARNING: skipping extraction even though the extracted netlist is "
                f"older than the layout file: {extracted_netlist} < {layout_file}",
                file=sys.stderr,
            )
    else:
        run_extraction = force_extraction
        if force_extraction:
            print(
                "WARNING: forcing extraction even though the extracted netlist is "
                f"newer than or the same age as the layout file: {extracted_netlist}",
                file=sys.stderr,
            )
        else:
            print(f"Reusing current extracted netlist: {extracted_netlist}")
    extraction_env = env.copy()
    extraction_env.update({
        "EXT_DIR": str(ext_dir.resolve()),
        "CIFIN_STYLE": "",
        "EXTRACT_STYLE": "",
    })
    if run_extraction:
        extraction = subprocess.run(
            [str(lvs_root / "run_extract"), str(config.resolve())], env=extraction_env
        )
        if extraction.returncode:
            return extraction.returncode
    check = subprocess.run(
        [str(lvs_root / "check_extraction"), str(ext_dir.resolve())],
        env=extraction_env, text=True, capture_output=True,
    )
    if check.stdout:
        print(check.stdout, end="")
    if check.stderr:
        print(check.stderr, end="", file=sys.stderr)
    if check.returncode:
        return check.returncode
    groups = _top_merge_short_groups(check.stdout, top_layout)
    repair = _repair_extracted_top_netlist(ext_dir, top_layout, groups)
    print(
        f"Repaired {top_layout}: added {len(repair['added_ports'])} port(s) and "
        f"{len(repair['added_resistors'])} zero-ohm resistor(s)."
    )
    result = subprocess.run(
        [str(lvs_root / "run_full_lvs"), "--noextract", str(config.resolve())],
        env=extraction_env,
    )
    return result.returncode
