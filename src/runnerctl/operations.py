"""Runner operations: converge, register, check, verify and inspect instances."""

from __future__ import annotations

import contextlib
import copy
import ctypes
import errno
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

from host_engine import (
    Change,
    Progress,
    atomic_write,
    directory_fd,
    ensure_directory,
    ensure_subordinate_range,
    inspect_subordinate_range,
    read_managed,
    remove_managed_file,
    render,
    subordinate_allocation,
)
from host_engine import (
    operation_lock as _operation_lock,
)
from host_engine.output import Style, decorated, styled

from . import diagnostics, inspection
from .config import HOST_DECLARATION
from .config import HostPaths as HostPaths
from .inspection import grp as grp
from .model import (
    REGISTRATION_TIMESTAMPS,
    RunnerError,
    gitlab_hostname,
    manager_matches,
    render_config,
    render_registration_template,
    render_service,
    validate_instances,
)

NOT_CHECKED = "Not checked: registration, network, services, images and containers."
"""The short form of the `Unread` items of a plan."""

PODMAN_IMAGE_MISSING = 1
"""`podman image exists` status for an image that is not present."""

CURL_COULD_NOT_RESOLVE = 6
"""curl status for a host name that the resolver did not resolve."""

PULL_TIMEOUT = 1800
"""Seconds for a command that can pull an image; each Runner account has its own store."""


DEFAULT_PATHS = HostPaths()

REGISTRY_RECORD = ".runnerctl-created"
"""Podman reads only `*.crt`, `*.cert` and `*.key` from a registry certificate directory."""

REGISTRY_STAGING = ".runnerctl-staging-"
"""The name prefix of a directory that only runnerctl writes, under its lock."""

REGISTRY_RECORD_TEXT = "runnerctl created this directory; it removes it with its last copy\n"


def run(
    argv: list[str],
    *,
    check: bool = True,
    capture: bool = False,
    env: dict[str, str] | None = None,
    timeout: float = 300,
    public: bool = False,
    expected: tuple[int, ...] = (0,),
    input: str | None = None,
    cwd: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command; report streams only for explicitly public operations.

    `cwd` sets the working directory; `None` keeps the caller's directory.

    Arguments, environment and `input` never appear in diagnostics. Sensitive commands
    retain only an executable/status summary, including in verbose mode.

    A successful public command prints only its notable lines, and with `capture`
    none. A failed or verbose one prints both streams.
    """
    if not argv:
        raise ValueError("native command is required")

    executable = Path(argv[0]).name
    if public and diagnostics.verbose():
        diagnostics.emit(f"+ {executable}")

    try:
        result = subprocess.run(
            argv,
            check=False,
            text=True,
            capture_output=True,
            env=env,
            timeout=timeout,
            input=input,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired as error:
        message = f"command timed out after {timeout}s: {executable}"
        if public:
            message += "\n" + diagnostics.streams(error.stdout, error.stderr)

        raise RunnerError(message) from None
    except OSError as error:
        raise RunnerError(
            f"command could not start: {executable} ({type(error).__name__})"
        ) from None

    if check and result.returncode != 0:
        message = f"command failed with exit code {result.returncode}: {executable}"
        if public:
            message += "\n" + diagnostics.streams(result.stdout, result.stderr)

        raise RunnerError(message)

    whole = diagnostics.verbose() or result.returncode not in expected
    if public and (whole or not capture):
        diagnostics.report(result.stdout, result.stderr, whole=whole)

    return result


@contextmanager
def operation_lock(path: Path = Path("/run/lock/runnerctl.lock")):
    """Serialize our mutations across instances, including shared sub-ID files."""
    with _operation_lock(path, label="Runner operation"):
        yield


@contextmanager
def progress_task(scope: str, label: str, progress: Progress | None = None):
    """Run a lifecycle boundary and close an owned renderer safely."""
    owner = progress is None
    current = progress or Progress(scope, verbose=diagnostics.verbose())
    try:
        with current.task(label):
            yield current
    finally:
        if owner:
            with contextlib.suppress(Exception):
                current.close()


def require_root() -> None:
    """Raise `RunnerError` unless the process runs as root."""
    if os.geteuid() != 0:
        raise RunnerError("this command must run as root")


def select_instance(instances: dict[str, Any], name: str) -> dict[str, Any]:
    """The declared instance `name`; raise `RunnerError` listing the known ones."""
    try:
        return instances[name]
    except KeyError as error:
        available = ", ".join(sorted(instances))
        raise RunnerError(f"unknown instance {name}; available: {available}") from error


def prepare_instance(
    name: str, command: str, instance: dict[str, Any], platform: dict[str, str]
) -> dict[str, Any]:
    """The instance that `command` acts on, with the UID and sub-ID ranges of its account.

    On a platform whose host creates accounts, an instance without a UID takes
    the UID from passwd and the ranges from the sub-ID files. There, `remove`
    acts on a declared instance before its declaration goes. Raise
    `RunnerError` before any host change if the platform does not support
    `command` or the instance, or if a command other than `status` lacks the
    account or its ranges.
    """
    account = instance["account"]
    if platform["accounts"] != "host":
        if account["uid"] is None:
            raise RunnerError(
                f"{account['user']} needs uid and subordinate_id_start on {platform['name']}"
            )

        return instance

    if command == "purge":
        raise RunnerError(
            "purge is not available on NixOS; run remove, then drop the instance"
            " from the NixOS configuration"
        )

    if instance["gitlab"]["caCertificate"] is not None:
        raise RunnerError(
            "gitlab.ca_certificate is not supported on NixOS; trust the CA in the NixOS configuration"
        )

    if command == "status":
        return _status_identity(name, instance)

    resolved = _host_identity(instance, DEFAULT_PATHS)
    account = resolved["account"]
    if None in (account["uid"], account["subUid"], account["subGid"]):
        raise RunnerError(
            f"{account['user']} has no account or sub-ID range on this host; "
            f"declare it in {HOST_DECLARATION}"
        )

    validate_instances({name: resolved})

    return resolved


def _status_identity(name: str, instance: dict[str, Any]) -> dict[str, Any]:
    """The host identity for `status`; an unusable range becomes a missing one.

    `status` reports such a range as drift, as it does for a declared range.
    """
    try:
        resolved = _host_identity(instance, DEFAULT_PATHS)
        account = resolved["account"]
        if account["uid"] is not None:
            if account["subUid"] is None or account["subGid"] is None:
                raise RunnerError("the host allocated only one sub-ID range")

            validate_instances({name: resolved})
    except RunnerError:
        resolved = copy.deepcopy(instance)
        resolved["account"] |= {"subUid": None, "subGid": None}

    return resolved


def _host_identity(instance: dict[str, Any], paths: HostPaths) -> dict[str, Any]:
    """`instance` with the UID and ranges that the host gave its account, if any."""
    account = instance["account"]
    if account["uid"] is not None:
        return instance

    try:
        entry = pwd.getpwnam(account["user"])
    except KeyError:
        return instance

    aliases = (str(entry.pw_uid),)
    resolved = copy.deepcopy(instance)
    resolved["account"] |= {
        "uid": entry.pw_uid,
        "subUid": subordinate_allocation(paths.subuid, entry.pw_name, aliases=aliases),
        "subGid": subordinate_allocation(paths.subgid, entry.pw_name, aliases=aliases),
    }

    return resolved


def required_interface_is_up(name: str | None, ip_path: str) -> None:
    """Raise `RunnerError` unless network interface `name` exists and is up.

    `None` means no interface is required.
    """
    if name is None:
        return

    result = run(
        [ip_path, "-json", "link", "show", "dev", name], capture=True, check=False, public=True
    )
    if result.returncode != 0:
        raise RunnerError(f"required network interface is missing: {name}")

    links = json.loads(result.stdout)
    if len(links) != 1 or "UP" not in links[0].get("flags", []):
        raise RunnerError(f"required network interface is not up: {name}")


def ensure_account(instance: dict[str, Any], platform: dict[str, str]) -> pwd.struct_passwd:
    """Return the Runner account, creating it and its home if it is absent.

    Raise `RunnerError` if the declared UID belongs to another account, or if
    an existing account differs from the declaration.
    """
    account = instance["account"]
    entry = inspection.inspect_account(instance)
    if entry is None:
        run(
            [
                platform["useradd"],
                "--create-home",
                "--home-dir",
                account["home"],
                "--shell",
                "/bin/bash",
                "--uid",
                str(account["uid"]),
                "--user-group",
                account["user"],
            ],
            public=True,
        )
        run([platform["usermod"], "--lock", account["user"]], public=True)
        entry = inspection.inspect_account(instance)
        if entry is None:
            raise RunnerError(f"Runner account was not created: {account['user']}")

    require_locked_password(entry, platform)

    return entry


def host_account(
    instance: dict[str, Any], platform: dict[str, str], paths: HostPaths
) -> pwd.struct_passwd:
    """Return the Runner account that the host configuration declares.

    Raise `RunnerError` unless the account exists as declared, has its
    sub-ID ranges, lingers and has a locked password. Change nothing.
    """
    account = instance["account"]
    entry = inspection.inspect_account(instance)
    aliases = () if entry is None else (str(entry.pw_uid),)
    if (
        entry is None
        or not (paths.linger / entry.pw_name).is_file()
        or not subordinate_range_matches(
            paths.subuid, entry.pw_name, account["subUid"], aliases=aliases
        )
        or not subordinate_range_matches(
            paths.subgid, entry.pw_name, account["subGid"], aliases=aliases
        )
    ):
        raise RunnerError(
            f"{account['user']} must exist with its sub-ID ranges and linger; "
            f"declare it in {HOST_DECLARATION}"
        )

    require_locked_password(entry, platform)

    return entry


def require_locked_password(entry: pwd.struct_passwd, platform: dict[str, str]) -> None:
    """Raise `RunnerError` unless the account's password is locked."""
    password = run([platform["passwd"], "--status", entry.pw_name], capture=True, public=True)
    fields = password.stdout.split()
    if len(fields) < 2 or fields[0] != entry.pw_name or fields[1] != "L":
        raise RunnerError(
            "Runner account must have a locked password; reconcile ownership manually"
        )


def registration_metadata(config_path: Path) -> dict[str, str]:
    """The token, ID and token timestamps of the one registration in a config.

    Return an empty mapping when the config holds no registration. Raise
    `RunnerError` if it is not TOML or holds more than one or a malformed
    registration; messages never contain the token.
    """
    registration = _single_registration(config_path)
    if registration is None:
        return {}

    token = registration.get("token")
    if not isinstance(token, str) or not token:
        raise RunnerError("dedicated Runner config contains an incomplete registration")

    metadata = {"token": token}
    if "id" in registration:
        metadata["id"] = _registration_id(registration["id"])

    for key in REGISTRATION_TIMESTAMPS:
        if key in registration:
            metadata[key] = _registration_timestamp(registration[key])

    return metadata


def _single_registration(config_path: Path) -> dict[str, Any] | None:
    try:
        document = tomllib.loads(read_managed(config_path))
    except (ValueError, UnicodeError):
        raise RunnerError("dedicated Runner config is invalid TOML") from None

    registrations: object = document.get("runners", [])
    if not isinstance(registrations, list):
        raise RunnerError("dedicated Runner registrations must be a list")

    entries = cast("list[object]", registrations)
    if len(entries) > 1:
        raise RunnerError("dedicated Runner config contains multiple registrations")

    if not entries:
        return None

    if not isinstance(entries[0], dict):
        raise RunnerError("dedicated Runner config contains an incomplete registration")

    return cast("dict[str, Any]", entries[0])


def _registration_id(value: object) -> str:
    if type(value) is not int or value <= 0:
        raise RunnerError("dedicated Runner registration has an invalid ID")

    return str(value)


def _registration_timestamp(value: object) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise RunnerError("dedicated Runner registration has an invalid timestamp")

    return value.isoformat().replace("+00:00", "Z")


def session_environment(
    entry: pwd.struct_passwd, runtime: Path = DEFAULT_PATHS.runtime
) -> dict[str, str]:
    """The Runner account's home, runtime directory and user bus."""
    runtime_dir = runtime / str(entry.pw_uid)

    return {
        "HOME": entry.pw_dir,
        "XDG_RUNTIME_DIR": str(runtime_dir),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime_dir}/bus",
    }


def runner_config(entry: pwd.struct_passwd) -> Path:
    """The manager config inside the Runner account's private directory."""
    return Path(entry.pw_dir) / "gitlab-runner/config/config.toml"


def as_account(entry: pwd.struct_passwd, platform: dict[str, str]) -> list[str]:
    """The argv prefix that runs a command as the Runner account, without a PAM session.

    `setpriv` keeps the environment and execs the command, so a timeout signals
    the command itself. It must not set no_new_privs: rootless Podman needs the
    setuid `newuidmap` and `newgidmap`.
    """
    return [
        platform["setpriv"],
        f"--reuid={entry.pw_name}",
        f"--regid={entry.pw_gid}",
        "--init-groups",
        "--",
    ]


def run_as(
    entry: pwd.struct_passwd,
    argv: list[str],
    *,
    platform: dict[str, str],
    capture: bool = False,
    check: bool = True,
    public: bool = False,
    expected: tuple[int, ...] = (0,),
    timeout: float = 300,
) -> subprocess.CompletedProcess[str]:
    """Run `argv` as the Runner account with its user bus and runtime directory.

    The command runs from `/`: the caller's directory can deny the Runner account.
    """
    session = [f"{name}={value}" for name, value in session_environment(entry).items()]

    return run(
        [
            *as_account(entry, platform),
            platform["env"],
            "--ignore-environment",
            f"PATH={platform['path']}",
            *session,
            *argv,
        ],
        capture=capture,
        check=check,
        public=public,
        expected=expected,
        timeout=timeout,
        cwd="/",
    )


def ensure_directories(entry: pwd.struct_passwd) -> tuple[Path, Path, Path]:
    """Create the account's private Runner directories.

    Return the config, cache and systemd user unit directories.
    """
    root = Path(entry.pw_dir) / "gitlab-runner"
    config_dir = root / "config"
    cache_dir = root / "cache"
    unit_dir = Path(entry.pw_dir) / ".config/systemd/user"
    for path in (
        root,
        config_dir,
        cache_dir,
        Path(entry.pw_dir) / ".config",
        unit_dir.parent,
        unit_dir,
    ):
        ensure_directory(path, mode=0o700, uid=entry.pw_uid, gid=entry.pw_gid)

    return config_dir, cache_dir, unit_dir


def wait_for_path(path: Path, timeout: float = 30.0) -> None:
    """Wait until `path` exists; raise `RunnerError` after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return

        time.sleep(0.25)

    raise RunnerError(f"timed out waiting for required runtime path: {path}")


def registry_record(directory: Path) -> Path:
    """The file that records that runnerctl created the registry directory `directory`."""
    return directory / REGISTRY_RECORD


def registry_staging(directory: Path) -> Path:
    """The directory where runnerctl prepares and removes `directory`."""
    return directory.parent / f"{REGISTRY_STAGING}{directory.name}"


ADAPTER_TEMPORARY = re.compile(r"\.host-engine-[0-9a-f]{32}")
"""The name of a temporary file that `atomic_write` leaves after a crash."""

RENAME_NOREPLACE = 1
"""The `renameat2` flag that refuses an existing target, even an empty directory."""


@dataclass(frozen=True)
class RegistryWithdrawal:
    """A registry directory that runnerctl created, and its staging temporary files."""

    directory: Path
    temporaries: tuple[Path, ...]

    def items(self) -> list[str]:
        """The removal items, in the order of the removal."""
        return [f"remove temporary file {path}" for path in self.temporaries] + [
            f"remove registry certificate directory {self.directory}"
        ]


def _entries(directory: Path) -> set[str] | None:
    """The entry names of a root-owned directory, or `None` for any other path."""
    info = inspection.path_info(directory)
    if info is None or not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
        return None

    try:
        with directory_fd(directory) as descriptor:
            return set(os.listdir(descriptor))
    except FileNotFoundError:
        # A concurrent removal can take the directory after its inspection.
        return None


def _root_file(path: Path) -> bool:
    info = inspection.path_info(path)
    return info is not None and stat.S_ISREG(info.st_mode) and info.st_uid == 0


def _staging(directory: Path) -> RegistryWithdrawal | None:
    """The staging directory of `directory` as runnerctl's own, or `None`.

    It holds at most the record and adapter temporary files, all root-owned
    regular files. Only runnerctl writes there, under its lock.
    """
    staging = registry_staging(directory)
    entries = _entries(staging)
    if entries is None:
        return None

    temporaries = {name for name in entries if ADAPTER_TEMPORARY.fullmatch(name)}
    if not entries - temporaries <= {REGISTRY_RECORD}:
        return None

    if not all(_root_file(staging / name) for name in entries):
        return None

    return RegistryWithdrawal(staging, tuple(sorted(staging / name for name in temporaries)))


def _recorded(directory: Path, copy: Path | None) -> tuple[bool, list[Path]]:
    """Whether `directory` holds its root-owned record and nothing else once
    `copy` is gone, and the adapter temporary files that block its removal.

    Another host-engine user can be writing such a file, so it is never removed.
    """
    entries = _entries(directory)
    if entries is None or not _root_file(registry_record(directory)):
        return False, []

    temporaries = {name for name in entries if ADAPTER_TEMPORARY.fullmatch(name)}
    if entries - temporaries - ({copy.name} if copy else set()) != {REGISTRY_RECORD}:
        return False, []

    return not temporaries, sorted(directory / name for name in temporaries)


def _write_record(directory: Path) -> None:
    atomic_write(registry_record(directory), REGISTRY_RECORD_TEXT, mode=0o644, uid=0, gid=0)


def _restore_record(directory: Path, staging: Path) -> None:
    """Write the record again into `staging`; never create the directory."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        _write_record_at(staging, flags)
    except (FileNotFoundError, FileExistsError):
        pass
    except OSError as error:
        raise RunnerError(
            f"cannot remove registry certificate directory: {directory}; it is now {staging}"
        ) from error


def _write_record_at(directory: Path, flags: int) -> None:
    with directory_fd(directory) as parent:
        descriptor = os.open(REGISTRY_RECORD, flags, 0o644, dir_fd=parent)
        try:
            os.write(descriptor, REGISTRY_RECORD_TEXT.encode())
            os.fchown(descriptor, 0, 0)
            os.fchmod(descriptor, 0o644)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

        os.fsync(parent)


def _renameat2() -> Callable[..., int] | None:
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        return None

    return cast("Callable[..., int] | None", getattr(libc, "renameat2", None))


def _rename_noreplace(
    parent: int, source: str, target: Path, action: Literal["create", "remove"]
) -> None:
    """Rename `source` to `target` under `parent`; refuse an existing `target`."""
    directory = target if action == "create" else target.with_name(source)
    failed = f"cannot {action} registry certificate directory"
    unsupported = f"{failed} without renameat2 and RENAME_NOREPLACE: {directory}"
    renameat2 = _renameat2()
    if renameat2 is None:
        raise RunnerError(unsupported)

    names = (os.fsencode(source), os.fsencode(target.name))
    if renameat2(parent, names[0], parent, names[1], RENAME_NOREPLACE) == 0:
        return

    error = ctypes.get_errno()
    if error == errno.ENOENT:
        raise FileNotFoundError(error, os.strerror(error), source)

    if error == errno.EEXIST:
        raise RunnerError(f"registry certificate directory appeared: {target}")

    if error in (errno.ENOSYS, errno.EINVAL):
        raise RunnerError(unsupported)

    raise RunnerError(f"{failed}: {directory}")


def _create_registry_directory(directory: Path, before_change: Callable[[], None] | None) -> None:
    """Create `directory` with its record, so it never exists without the record."""
    staging = registry_staging(directory)
    leftover = None
    if inspection.path_info(staging) is not None:
        leftover = _staging(directory)
        if leftover is None:
            raise RunnerError(f"unexpected registry certificate staging directory: {staging}")

    if before_change is not None:
        before_change()

    with directory_fd(directory.parent, create=True) as parent:
        with contextlib.suppress(FileExistsError):
            os.mkdir(staging.name, 0o755, dir_fd=parent)

        with directory_fd(staging) as descriptor:
            _unlink(
                descriptor,
                [path.name for path in leftover.temporaries] if leftover else [],
                staging,
            )
            os.fchown(descriptor, 0, 0)
            os.fchmod(descriptor, 0o755)

        _write_record(staging)
        with directory_fd(staging) as descriptor:
            os.fsync(descriptor)

        _rename_noreplace(parent, staging.name, directory, "create")
        os.fsync(parent)


def registry_withdrawals(directory: Path, copy: Path | None = None) -> list[RegistryWithdrawal]:
    """What a withdrawal removes once `copy` in `directory` is gone.

    `directory` qualifies with its record and a free staging name; its staging
    directory qualifies with at most the record and adapter temporary files.
    """
    removable = _recorded(directory, copy)[0] and not _foreign_staging(directory)
    found = [
        RegistryWithdrawal(directory, ()) if removable else None,
        _staging(directory),
    ]

    return [withdrawal for withdrawal in found if withdrawal is not None]


def _foreign_staging(directory: Path) -> bool:
    """Whether another program or an operator uses the staging name of `directory`."""
    return (
        inspection.path_info(registry_staging(directory)) is not None
        and _staging(directory) is None
    )


def registry_blockers(directory: Path, copy: Path | None = None) -> list[str]:
    """What keeps the recorded `directory`: adapter temporary files, or a foreign staging name."""
    recorded, temporaries = _recorded(directory, copy)
    blockers = [f"temporary file {path}" for path in temporaries]
    if recorded and _foreign_staging(directory):
        blockers = [f"staging directory {registry_staging(directory)}"]

    return [
        f"registry certificate directory {directory}: {blocker} blocks its removal"
        for blocker in blockers
    ]


def registry_keeps(directory: Path, copy: Path, *, withdrawn: bool) -> list[str]:
    """Why `directory` stays once `copy` is gone; empty when nothing keeps it.

    Without a `withdrawn` copy, only a recorded directory is worth a report: any
    other one belongs to an operator or to another instance.
    """
    blockers = registry_blockers(directory, copy)
    if blockers:
        return [f"keep {blocker}" for blocker in blockers]

    if (
        not withdrawn
        or inspection.path_info(directory) is None
        or registry_withdrawals(directory, copy)
    ):
        return []

    keep = f"keep registry certificate directory {directory}:"
    others = (_entries(directory) or set()) - {copy.name, REGISTRY_RECORD}
    if others:
        return [f"{keep} it holds other entries"]

    return [f"{keep} runnerctl cannot prove that it created it"]


@dataclass(frozen=True)
class CopyWithdrawal:
    """The withdrawal of the CA copies of one GitLab host without a declared CA.

    `copies` holds the present copies in the order of their removal. `kept` is the
    reason to leave them all, when runnerctl cannot prove that it wrote them.
    """

    registry: Path
    copies: tuple[Path, ...]
    kept: str | None


def copy_withdrawals(
    instance: dict[str, Any], platform: dict[str, str], certificates: Path, uid: int
) -> list[CopyWithdrawal]:
    """What `reconcile` withdraws, and what `plan` lists.

    `certificates` holds the manager copies of the Runner account `uid`.
    """
    found: list[CopyWithdrawal] = []
    for registry in _withdrawn_hosts(instance, platform):
        manager = certificates / f"{registry.parent.name}.crt"
        copies: tuple[Path, ...] = ()
        kept = None
        if inspection.path_info(registry) is not None:
            if _own_copies(manager, registry, uid):
                # The registry copy goes last: the next run finds an interrupted withdrawal by it.
                copies = (registry,)
                if inspection.path_info(manager) is not None:
                    copies = (manager, registry)
            else:
                kept = (
                    f"keep CA copies {manager} and {registry}: runnerctl cannot prove that it"
                    " wrote both; remove by hand each one that no program needs"
                )

        found.append(CopyWithdrawal(registry, copies, kept))

    return found


def _withdrawn_hosts(instance: dict[str, Any], platform: dict[str, str]) -> list[Path]:
    """The registry copy path of each GitLab host whose CA copies must go.

    The name of a registry copy holds the service name, so it finds the hosts of
    earlier declarations. A directory with only its record, or a staging directory,
    is the rest of an interrupted operation. The copy itself can be absent.
    """
    root = Path(platform["containerCertsDirectory"])
    name = f"runnerctl-{instance['runner']['serviceName']}.crt"
    declared = root / gitlab_hostname(instance)
    try:
        with directory_fd(root) as descriptor:
            entries = os.listdir(descriptor)
    except FileNotFoundError:
        entries = []

    hosts = {entry.removeprefix(REGISTRY_STAGING) for entry in entries}
    found = {
        directory
        for directory in (root / host for host in hosts if host and not host.startswith("."))
        if _holds_copy(directory, name)
        or _recorded(directory, None)[0]
        or _staging(directory) is not None
    }
    if instance["gitlab"].get("caCertificate"):
        found.discard(declared)
    else:
        found.add(declared)

    return [directory / name for directory in sorted(found)]


def _holds_copy(directory: Path, name: str) -> bool:
    """Whether the real directory `directory` has an entry `name`; never follow a symlink."""
    info = inspection.path_info(directory)

    return (
        info is not None
        and stat.S_ISDIR(info.st_mode)
        and inspection.path_info(directory / name) is not None
    )


def _own_copies(manager: Path, registry: Path, uid: int) -> bool:
    """Whether runnerctl wrote both copies.

    Its service name in the file name proves the registry copy. The manager copy
    has a name that an operator can use too, so it must equal the registry copy.
    """
    registry_info = inspection.path_info(registry)
    if registry_info is None or not inspection.is_owned_file(registry_info, 0):
        return False

    manager_info = inspection.path_info(manager)
    if manager_info is None:
        return True

    return inspection.is_owned_file(manager_info, uid) and inspection.certificate_text(
        manager
    ) == inspection.certificate_text(registry)


def _withdraw_copies(
    instance: dict[str, Any],
    entry: pwd.struct_passwd,
    certificates: Path,
    platform: dict[str, str],
    before_change: Callable[[], None] | None,
) -> bool:
    """Remove the CA copies of each host without a declared CA; return whether one went away."""
    changed = False
    declared = gitlab_hostname(instance)
    for withdrawal in copy_withdrawals(instance, platform, certificates, entry.pw_uid):
        if withdrawal.kept is not None:
            print(withdrawal.kept)
            continue

        for path in withdrawal.copies:
            changed |= remove_managed_file(path, before_change)

        directory = withdrawal.registry.parent
        # A leftover directory of another host has no copy that this Runner reads, so its
        # removal needs no pending marker, which would restart the service.
        marks = bool(withdrawal.copies) or directory.name == declared
        changed |= withdraw_registry_directory(directory, before_change if marks else None)
        for reason in registry_keeps(
            directory, withdrawal.registry, withdrawn=bool(withdrawal.copies)
        ):
            print(reason)

    return changed


def _unlink(descriptor: int, names: list[str], directory: Path) -> None:
    for name in names:
        try:
            os.unlink(name, dir_fd=descriptor)
        except FileNotFoundError:
            continue
        except OSError:
            raise RunnerError(
                f"cannot remove registry certificate directory: {directory}"
            ) from None


def _remove_staging(withdrawal: RegistryWithdrawal) -> None:
    """Remove a staging directory; an interruption leaves one that the next run finds."""
    staging = withdrawal.directory
    names = [path.name for path in withdrawal.temporaries] + [REGISTRY_RECORD]
    try:
        with directory_fd(staging.parent) as parent:
            with directory_fd(staging) as descriptor:
                _unlink(descriptor, names, staging)
                os.fsync(descriptor)

            os.rmdir(staging.name, dir_fd=parent)
            os.fsync(parent)
    except FileNotFoundError:
        return
    except OSError:
        raise RunnerError(f"cannot remove registry certificate directory: {staging}") from None


def _remove_recorded(directory: Path) -> None:
    """Remove the recorded `directory` through its staging name.

    Without its record, only the staging name proves that runnerctl owns the
    directory. So the rename comes before the record goes. A failure undoes both.
    """
    staging = registry_staging(directory)
    if inspection.path_info(staging) is not None:
        raise RunnerError(f"unexpected registry certificate staging directory: {staging}")

    failed = f"cannot remove registry certificate directory: {directory}"
    with contextlib.suppress(FileNotFoundError), directory_fd(directory.parent) as parent:
        _rename_noreplace(parent, directory.name, staging, "remove")
        os.fsync(parent)
        try:
            # `rmdir` refuses a file that another program added after the inspection.
            _remove_staging(RegistryWithdrawal(staging, ()))
        except RunnerError:
            _restore_record(directory, staging)
            with contextlib.suppress(FileNotFoundError):
                _rename_noreplace(parent, staging.name, directory, "create")

            os.fsync(parent)

            raise RunnerError(failed) from None


def withdraw_registry_directory(
    directory: Path, before_change: Callable[[], None] | None = None
) -> bool:
    """Remove `directory` and its staging directory when runnerctl created them.

    Return whether a directory went away. Never remove recursively.
    """
    removable = registry_withdrawals(directory)
    for withdrawal in reversed(removable):
        if before_change is not None:
            before_change()

        if withdrawal.directory == directory:
            _remove_recorded(directory)
        else:
            _remove_staging(withdrawal)

    return bool(removable)


def reconcile_ca(
    instance: dict[str, Any],
    entry: pwd.struct_passwd,
    config_dir: Path,
    platform: dict[str, str],
    before_change: Callable[[], None] | None = None,
) -> bool:
    """Install or remove the GitLab CA for the manager, the host and Podman.

    Also remove the copies of each GitLab host that the declaration no longer
    names. Return whether a certificate or its directory changed. `before_change`
    runs before each mutation.
    """
    hostname = gitlab_hostname(instance)
    service_name = instance["runner"]["serviceName"]
    manager_certificate = config_dir / "certs" / f"{hostname}.crt"
    system_certificate = Path(platform["caAnchorDirectory"]) / f"runnerctl-{service_name}.crt"
    registry_certificate = (
        Path(platform["containerCertsDirectory"]) / hostname / f"runnerctl-{service_name}.crt"
    )
    source = instance["gitlab"].get("caCertificate")
    changed = False
    system_trust_changed = False
    trust_pending = config_dir / ".trust.pending"

    def mark_trust():
        if before_change is not None:
            before_change()

        atomic_write(trust_pending, "pending\n", mode=0o600, uid=entry.pw_uid, gid=entry.pw_gid)

    if source:
        source_path = Path(source)
        if source_path.suffix.lower() not in {".crt", ".pem"} or not source_path.is_file():
            raise RunnerError("GitLab CA certificate must be a readable .crt or .pem file")

        content = source_path.read_text()
        ensure_directory(manager_certificate.parent, mode=0o700, uid=entry.pw_uid, gid=entry.pw_gid)
        if inspection.path_info(registry_certificate.parent) is None:
            _create_registry_directory(registry_certificate.parent, before_change)

        # `inspect_policy` refused a registry directory with other metadata; never change it here.
        ensure_directory(system_certificate.parent, mode=0o755, uid=0, gid=0)
        # The registry copy goes first: it proves the manager copy, and finds an interrupted install.
        registry_changed = atomic_write(
            registry_certificate,
            content,
            mode=0o644,
            uid=0,
            gid=0,
            before_change=before_change,
        )
        manager_changed = atomic_write(
            manager_certificate,
            content,
            mode=0o600,
            uid=entry.pw_uid,
            gid=entry.pw_gid,
            before_change=before_change,
        )
        system_trust_changed = atomic_write(
            system_certificate,
            content,
            mode=0o644,
            uid=0,
            gid=0,
            before_change=mark_trust,
        )
        changed = manager_changed or system_trust_changed or registry_changed
    else:
        system_trust_changed = remove_managed_file(system_certificate, mark_trust)
        changed = system_trust_changed

    changed |= _withdraw_copies(
        instance, entry, manager_certificate.parent, platform, before_change
    )
    if system_trust_changed or trust_pending.exists():
        run([platform["trust"], "extract-compat"], public=True)
        remove_managed_file(trust_pending)

    return changed


def verify_rootless_podman(
    entry: pwd.struct_passwd,
    platform: dict[str, str],
) -> None:
    """Raise `RunnerError` unless the account runs rootless Podman 4.2.0+."""
    podman_path = platform["podman"]
    version_result = run_as(
        entry, [podman_path, "--version"], platform=platform, capture=True, public=True
    )
    version_match = re.search(r"(\d+)\.(\d+)\.(\d+)", version_result.stdout)
    if version_match is None or tuple(map(int, version_match.groups())) < (4, 2, 0):
        raise RunnerError("rootless Podman 4.2.0 or newer is required")

    info_result = run_as(
        entry,
        [podman_path, "info", "--format", "json"],
        platform=platform,
        capture=True,
    )
    info = json.loads(info_result.stdout)
    if not info.get("host", {}).get("security", {}).get("rootless", False):
        raise RunnerError(f"Podman is not rootless for {entry.pw_name}")

    if info.get("host", {}).get("networkBackend") != "netavark":
        raise RunnerError(f"Podman does not use netavark for {entry.pw_name}")


def verify_aardvark(platform: dict[str, str]) -> None:
    """Raise `RunnerError` unless aardvark-dns is newer than 1.10.0."""
    result = run([platform["aardvarkDns"], "--version"], capture=True, public=True)
    version = re.search(r"(\d+)\.(\d+)\.(\d+)", result.stdout + result.stderr)
    if version is None or tuple(map(int, version.groups())) <= (1, 10, 0):
        raise RunnerError("aardvark-dns newer than 1.10.0 is required")


def health_command(instance: dict[str, Any], platform: dict[str, str]) -> list[str]:
    """The curl command line that checks the GitLab health URL."""
    command = [
        platform["curl"],
        "--disable",
        "--fail",
        "--silent",
        "--show-error",
        "--output",
        "/dev/null",
        "--connect-timeout",
        "10",
        "--max-time",
        "30",
    ]
    ca_certificate = instance["gitlab"].get("caCertificate")
    if ca_certificate:
        command.extend(["--cacert", ca_certificate])

    command.append(instance["gitlab"]["healthUrl"])

    return command


def check_prerequisites(instance: dict[str, Any], platform: dict[str, str]) -> None:
    """Raise `RunnerError` unless the host has every executable and interface."""
    required_interface_is_up(instance["network"].get("requiredInterface"), platform["ip"])
    tools = [
        "curl",
        "env",
        "podman",
        "ip",
        "aardvarkDns",
        "passwd",
        "setpriv",
        "systemctl",
        "timeout",
    ]
    if platform["accounts"] != "host":
        tools += ["useradd", "usermod", "loginctl"]

    executables = [platform[key] for key in tools]
    if instance["gitlab"].get("caCertificate"):
        executables.append(platform["trust"])

    for executable in executables:
        if not Path(executable).is_file():
            raise RunnerError(f"required host executable is missing: {executable}")

    if not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
        raise RunnerError("rootless Podman Runner hosts require cgroup v2")

    verify_aardvark(platform)
    run(health_command(instance, platform), capture=True, public=True)


def _check_impl(
    instance_name: str,
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    progress: Progress,
) -> None:
    require_root()
    with progress.task("Checking prerequisites"):
        check_prerequisites(instance, platform)

    with progress.external_output():
        print(f"{instance_name}: prerequisites ready")


def check(instance_name: str, instance: dict[str, Any], platform: dict[str, str]) -> None:
    """Check the host prerequisites of one instance without changing anything."""
    with progress_task("runnerctl check", "Running check") as progress:
        _check_impl(instance_name, instance, platform, progress=progress)


def inspect_policy(
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    paths: HostPaths | None = None,
    retirement_allowed: bool = True,
) -> list[Change]:
    """Inspect static policy without native commands or registration-content reads."""
    return inspection.inspect_policy(
        instance, platform, paths=paths or DEFAULT_PATHS, retirement_allowed=retirement_allowed
    )


def preflight(instance_name: str, instance: dict[str, Any], platform: dict[str, str]) -> None:
    """Validate observable policy; runtime prerequisites remain explicitly deferred."""
    require_root()
    inspect_policy(instance, platform)
    print(
        f"{instance_name}: static policy checked; runtime prerequisites deferred to reconciliation"
    )


def plan(
    instance_name: str, instance: dict[str, Any], platform: dict[str, str], *, as_json: bool = False
) -> None:
    """Print observable changes and explicitly deferred runtime checks.

    Unchanged items are only counted, unless the invocation is verbose. One
    quiet line then stands for what each plan leaves out: without it, a plan
    with no change would claim more than it checked. The JSON list always
    holds each item.
    """
    require_root()
    changes = inspect_policy(instance, platform)
    if as_json:
        print(json.dumps([{"kind": change.kind, "text": change.text} for change in changes]))
    else:
        color = decorated(sys.stdout)
        shown = changes
        if not diagnostics.verbose():
            shown = [change for change in changes if not isinstance(change, inspection.Unread)]
            print(styled(NOT_CHECKED, Style.QUIET, color=color))

        print(
            render(
                shown,
                f"{instance_name} Runner",
                color=color,
                verbose=diagnostics.verbose(),
            )
        )


def _reconcile_impl(
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    paths: HostPaths = DEFAULT_PATHS,
    progress: Progress,
) -> bool:
    """Converge one instance; return whether anything changed.

    A pending marker is written before the first trust, configuration,
    unit, image or service change, and removed only after the service runs
    as declared, so an interrupted run restarts the service on the next one.
    Account, sub-ID and user-manager preparation run before it; they are
    idempotent and need no marker.
    """
    require_root()
    inspect_policy(instance, platform, paths=paths, retirement_allowed=False)
    with progress.task("Checking prerequisites"):
        check_prerequisites(instance, platform)

    with progress.task("Preparing account, sub-IDs and runtime"), progress.external_output():
        entry, config_dir, unit_dir = _prepare_account(instance, platform, paths)

    pending = config_dir / ".reconcile.pending"

    def mark_pending() -> None:
        _write_private(entry, pending, "pending\n")

    with progress.task("Reconciling trust and configuration"), progress.external_output():
        ca_changed = reconcile_ca(instance, entry, config_dir, platform, mark_pending)
        files_changed, unit_changed = _write_configuration(
            instance, platform, entry, config_dir, unit_dir, mark_pending
        )

    retry_pending = pending.exists()
    with progress.task("Preparing user services"), progress.external_output():
        if unit_changed or retry_pending:
            user_systemctl(entry, platform, "daemon-reload")

        user_systemctl(entry, platform, "enable", "--now", "podman.socket")

    with progress.task("Preparing manager image"):
        image_pulled = _ensure_manager_image(instance, platform, entry, mark_pending, progress)

    with progress.task("Converging Runner service"), progress.external_output():
        service_started, manager_drift = _converge_service(
            instance, platform, entry, mark_pending, restart=retry_pending or image_pulled
        )

    remove_managed_file(pending)

    return (
        retry_pending
        or files_changed
        or unit_changed
        or ca_changed
        or image_pulled
        or manager_drift
        or service_started
    )


def _prepare_account(
    instance: dict[str, Any], platform: dict[str, str], paths: HostPaths
) -> tuple[pwd.struct_passwd, Path, Path]:
    """Ensure the account, its sub-IDs, its user manager and rootless Podman.

    On a platform whose host creates accounts, only check the account.
    """
    if platform["accounts"] == "host":
        entry = host_account(instance, platform, paths)
    else:
        entry = ensure_account(instance, platform)
        account = instance["account"]
        ensure_subordinate_range(
            paths.subuid, entry.pw_name, account["subUid"], aliases=(str(entry.pw_uid),)
        )
        ensure_subordinate_range(
            paths.subgid, entry.pw_name, account["subGid"], aliases=(str(entry.pw_uid),)
        )
        run([platform["loginctl"], "enable-linger", entry.pw_name], public=True)

    run([platform["systemctl"], "start", f"user@{entry.pw_uid}.service"], public=True)
    wait_for_path(paths.runtime / str(entry.pw_uid) / "bus")
    verify_rootless_podman(entry, platform)
    config_dir, _, unit_dir = ensure_directories(entry)

    return entry, config_dir, unit_dir


def _write_private(
    entry: pwd.struct_passwd,
    path: Path,
    text: str,
    before_change: Callable[[], None] | None = None,
) -> bool:
    """Write `path` owned by the Runner account with mode 0600."""
    return atomic_write(
        path,
        text,
        mode=0o600,
        uid=entry.pw_uid,
        gid=entry.pw_gid,
        before_change=before_change,
    )


def _write_configuration(
    instance: dict[str, Any],
    platform: dict[str, str],
    entry: pwd.struct_passwd,
    config_dir: Path,
    unit_dir: Path,
    mark_pending: Callable[[], None],
) -> tuple[bool, bool]:
    """Write the registration template, config and unit.

    Return whether the template or config changed, and whether the unit did.
    The config keeps the existing registration's token and ID.
    """
    config_path = config_dir / "config.toml"
    metadata = registration_metadata(config_path)
    template_changed = _write_private(
        entry,
        config_dir / "registration-template.toml",
        render_registration_template(instance),
        mark_pending,
    )
    config_changed = _write_private(
        entry, config_path, render_config(instance, metadata), mark_pending
    )
    unit_changed = _write_private(
        entry,
        unit_dir / f"{instance['runner']['serviceName']}.service",
        render_service(instance, platform),
        mark_pending,
    )

    return template_changed or config_changed, unit_changed


def user_systemctl(
    entry: pwd.struct_passwd, platform: dict[str, str], *args: str, query: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run `systemctl --user` as the Runner account.

    A `query` captures output and returns a nonzero status instead of raising.
    """
    return run_as(
        entry,
        [platform["systemctl"], "--user", *args],
        platform=platform,
        capture=query,
        check=not query,
        public=not query or args[0] == "is-active",
        expected=(0, 3, 4) if args[0] == "is-active" else (0,),
    )


def _ensure_manager_image(
    instance: dict[str, Any],
    platform: dict[str, str],
    entry: pwd.struct_passwd,
    mark_pending: Callable[[], None],
    progress: Progress,
) -> bool:
    """Pull the manager image if it is missing; return whether it was pulled."""
    image = instance["runner"]["managerImage"]
    exists = run_as(
        entry,
        [platform["podman"], "image", "exists", image],
        platform=platform,
        capture=True,
        check=False,
        public=True,
        expected=(0, PODMAN_IMAGE_MISSING),
    )
    if exists.returncode == 0:
        return False

    if exists.returncode != PODMAN_IMAGE_MISSING:
        raise RunnerError("unable to inspect the Runner manager image")

    mark_pending()
    with progress.external_output():
        run_as(
            entry,
            [platform["podman"], "pull", image],
            platform=platform,
            public=True,
            timeout=PULL_TIMEOUT,
        )

    return True


def _converge_service(
    instance: dict[str, Any],
    platform: dict[str, str],
    entry: pwd.struct_passwd,
    mark_pending: Callable[[], None],
    *,
    restart: bool,
) -> tuple[bool, bool]:
    """Enable the service and start or restart it as needed.

    Return whether it had to be started, and whether the running manager
    drifted from the declaration (which forces a restart).
    """
    unit = f"{instance['runner']['serviceName']}.service"
    user_systemctl(entry, platform, "enable", unit)
    active = user_systemctl(entry, platform, "is-active", unit, query=True).returncode == 0
    drift = active and inspect_manager(instance, platform, entry) != "matches-declaration"
    if drift:
        mark_pending()

    if not active:
        user_systemctl(entry, platform, "start", unit)
    elif restart or drift:
        user_systemctl(entry, platform, "restart", unit)

    return not active, drift


def reconcile(
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    paths: HostPaths | None = None,
    progress: Progress | None = None,
) -> bool:
    """Converge one instance; return whether anything changed."""
    with progress_task("runnerctl reconcile", "Reconciling Runner", progress) as current:
        return _reconcile_impl(instance, platform, paths=paths or DEFAULT_PATHS, progress=current)


def registration_command(
    entry: pwd.struct_passwd, service_name: str, platform: dict[str, str]
) -> list[str]:
    """Register inside the manager container; the token stays in the environment."""
    return [
        *as_account(entry, platform),
        platform["podman"],
        "exec",
        "--env",
        "CI_SERVER_URL",
        "--env",
        "CI_SERVER_TOKEN",
        "--env",
        "REGISTER_NON_INTERACTIVE",
        service_name,
        "gitlab-runner",
        "register",
        "--template-config",
        "/etc/gitlab-runner/registration-template.toml",
    ]


def _register_impl(
    instance: dict[str, Any], platform: dict[str, str], *, progress: Progress
) -> None:
    require_root()
    token = os.environ.get("GITLAB_RUNNER_TOKEN", "")
    if not (token.startswith("glrt-") or token.startswith("glrtr-")):
        raise RunnerError("GITLAB_RUNNER_TOKEN must contain a Runner authentication token")

    try:
        entry = pwd.getpwnam(instance["account"]["user"])
    except KeyError as error:
        raise RunnerError("reconcile the Runner instance before registration") from error

    metadata = registration_metadata(runner_config(entry))
    if "token" in metadata:
        if metadata["token"] != token:
            raise RunnerError("the dedicated stack already contains a different registration")

        reconcile(instance, platform, progress=progress)
        verify(instance, platform, progress=progress)

        return

    service_name = instance["runner"]["serviceName"]
    registration_env = {
        "PATH": platform["path"],
        **session_environment(entry),
        "CI_SERVER_URL": instance["gitlab"]["url"],
        "CI_SERVER_TOKEN": token,
        "REGISTER_NON_INTERACTIVE": "true",
    }
    with progress.external_output():
        result = subprocess.run(
            registration_command(entry, service_name, platform),
            env=registration_env,
            cwd="/",
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=120,
        )

    if result.returncode != 0:
        raise RunnerError("Runner registration failed; output was suppressed to protect the token")

    reconcile(instance, platform, progress=progress)
    verify(instance, platform, progress=progress)


def register(
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    progress: Progress | None = None,
) -> None:
    """Register one instance with GitLab, using the token from the environment."""
    with progress_task("runnerctl register", "Registering Runner", progress) as current:
        _register_impl(instance, platform, progress=current)


def validate_job_network(
    instance: dict[str, Any],
    platform: dict[str, str],
    entry: pwd.struct_passwd,
) -> None:
    """Raise `RunnerError` unless a job container can resolve and reach GitLab.

    Like a job container, the check ignores the `/etc/hosts` file of the host.
    The check uses a temporary Podman network, removed afterwards. When the lookup
    fails, it accepts IPv4-only resolution: one retry asks for the A record alone.
    """
    service_name = instance["runner"]["serviceName"]
    network_name = f"runnerctl-verify-{service_name}-{os.getpid()}"
    run_as(
        entry,
        [platform["podman"], "network", "create", network_name],
        platform=platform,
        capture=True,
    )
    try:
        command = [
            platform["podman"],
            "run",
            "--rm",
            "--pull=missing",
            "--network",
            network_name,
            "--no-hosts",
            # Only the Runner account can read the CA file, and it is root here.
            "--user",
            "0",
        ]
        dns = instance["network"].get("dns")
        if dns:
            command.extend(["--dns", dns])

        ca_certificate = instance["gitlab"].get("caCertificate")
        if ca_certificate:
            manager_certificate = (
                Path(entry.pw_dir)
                / "gitlab-runner/config/certs"
                / f"{gitlab_hostname(instance)}.crt"
            )
            command.extend(["--volume", f"{manager_certificate}:/tmp/runner-ca.crt:ro,Z"])

        command.extend(
            [
                instance["validation"]["image"],
                "--fail",
                "--silent",
                "--show-error",
                "--connect-timeout",
                "10",
                "--max-time",
                "30",
            ]
        )
        if ca_certificate:
            command.extend(["--cacert", "/tmp/runner-ca.crt"])

        command.append(instance["gitlab"]["healthUrl"])
        result = run_as(
            entry,
            command,
            platform=platform,
            capture=True,
            check=False,
            public=True,
            expected=(0, CURL_COULD_NOT_RESOLVE),
            timeout=PULL_TIMEOUT,
        )
        if result.returncode == CURL_COULD_NOT_RESOLVE:
            # Some resolvers answer NXDOMAIN to the AAAA query of an IPv4-only name.
            # curl's resolver then fails the lookup, although the A record exists.
            run_as(
                entry,
                [*command, "--ipv4"],
                platform=platform,
                capture=True,
                public=True,
                timeout=PULL_TIMEOUT,
            )
            diagnostics.emit("job network check passed over IPv4 only; the full lookup failed")
        elif result.returncode != 0:
            raise RunnerError(f"job network check failed with exit code {result.returncode}")
    finally:
        run_as(
            entry,
            [platform["podman"], "network", "rm", "--force", network_name],
            platform=platform,
            capture=True,
            check=False,
        )


def inspect_manager(
    instance: dict[str, Any],
    platform: dict[str, str],
    entry: pwd.struct_passwd,
    *,
    probe: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> Literal["absent", "matches-declaration", "drifted"]:
    """Compare the running manager container with the declaration."""

    def native_probe(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return run_as(entry, argv, platform=platform, capture=True, check=False)

    selected_probe = probe or native_probe
    result = selected_probe(
        [
            platform["podman"],
            "inspect",
            "--format",
            '{"running":{{json .State.Running}},"network":{{json .HostConfig.NetworkMode}},'
            '"privileged":{{json .HostConfig.Privileged}},"mounts":{{json .Mounts}},"image":{{json .Image}}}',
            instance["runner"]["serviceName"],
        ],
    )
    if result.returncode != 0:
        return "absent"

    image = selected_probe(
        [
            platform["podman"],
            "image",
            "inspect",
            "--format",
            "{{.Id}}",
            instance["runner"]["managerImage"],
        ],
    )
    try:
        matches = image.returncode == 0 and manager_matches(
            instance, entry.pw_uid, json.loads(result.stdout), image.stdout.strip()
        )
    except (ValueError, TypeError):
        matches = False

    return "matches-declaration" if matches else "drifted"


def _verify_impl(instance: dict[str, Any], platform: dict[str, str], *, progress: Progress) -> None:
    require_root()
    with progress.task("Checking runtime and socket"), progress.external_output():
        required_interface_is_up(instance["network"].get("requiredInterface"), platform["ip"])
        entry = pwd.getpwnam(instance["account"]["user"])
        verify_rootless_podman(entry, platform)
        verify_aardvark(platform)
        socket_path = DEFAULT_PATHS.runtime / str(entry.pw_uid) / "podman/podman.sock"
        if not socket_path.exists() or not stat.S_ISSOCK(socket_path.stat().st_mode):
            raise RunnerError(f"rootless Podman socket is unavailable for {entry.pw_name}")

    service_name = instance["runner"]["serviceName"]
    with progress.task("Checking registration and service"):
        metadata = registration_metadata(runner_config(entry))
        if "token" not in metadata:
            raise RunnerError("the dedicated Runner stack is not registered")

        run_as(
            entry,
            [platform["systemctl"], "--user", "is-active", f"{service_name}.service"],
            platform=platform,
            capture=True,
        )
        if inspect_manager(instance, platform, entry) != "matches-declaration":
            raise RunnerError("Runner manager does not match declared image, mounts or isolation")

    with progress.task("Checking GitLab verification"):
        runner_help = run_as(
            entry,
            [platform["podman"], "exec", service_name, "gitlab-runner", "--help"],
            platform=platform,
            capture=True,
        )
        if re.search(r"(?m)^\s+lint\s+", runner_help.stdout):
            run_as(
                entry,
                [
                    platform["podman"],
                    "exec",
                    service_name,
                    "gitlab-runner",
                    "lint",
                    "--config",
                    "/etc/gitlab-runner/config.toml",
                ],
                platform=platform,
                capture=True,
            )

        run_as(
            entry,
            [platform["podman"], "exec", service_name, "gitlab-runner", "verify"],
            platform=platform,
            capture=True,
        )

    with progress.task("Checking GitLab health"):
        run(health_command(instance, platform), capture=True, public=True)

    with progress.task("Checking disposable job network"), progress.external_output():
        validate_job_network(instance, platform, entry)


def subordinate_range_matches(
    path: Path, user: str, desired: dict[str, int] | None, *, aliases: tuple[str, ...] = ()
) -> bool:
    """Whether `path` allocates exactly the `desired` range to `user` once.

    A `desired` of `None` is a range that the host did not allocate.
    """
    if desired is None:
        return False

    try:
        return inspect_subordinate_range(path, user, desired, aliases=aliases)
    except RunnerError:
        return False


def verify(
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    progress: Progress | None = None,
) -> None:
    """Verify that one instance runs as declared and can reach GitLab."""
    with progress_task("runnerctl verify", "Verifying Runner", progress) as current:
        _verify_impl(instance, platform, progress=current)


def _status_impl(
    instance_name: str,
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    paths: HostPaths,
    progress: Progress,
) -> None:
    require_root()
    account_name = instance["account"]["user"]
    try:
        entry = pwd.getpwnam(account_name)
    except KeyError:
        with progress.external_output():
            print(
                f"{instance_name}: account=missing, subids=missing, socket=missing, "
                "service=unavailable, container=absent, registration=absent"
            )

        return

    environment = {"PATH": platform["path"], **session_environment(entry, paths.runtime)}
    result = run(
        [
            *as_account(entry, platform),
            platform["systemctl"],
            "--user",
            "is-active",
            f"{instance['runner']['serviceName']}.service",
        ],
        env=environment,
        capture=True,
        check=False,
        timeout=30,
        public=True,
        expected=(0, 3, 4),
        cwd="/",
    )
    state = diagnostics.redacted(result.stdout.strip()) or "unavailable"
    try:
        registered = (
            "present" if "token" in registration_metadata(runner_config(entry)) else "absent"
        )
    except RunnerError:
        registered = "invalid"

    socket_path = paths.runtime / str(entry.pw_uid) / "podman/podman.sock"
    socket_state = (
        "present"
        if socket_path.exists() and stat.S_ISSOCK(socket_path.stat().st_mode)
        else "missing"
    )
    account = instance["account"]
    subids = (
        "ok"
        if subordinate_range_matches(
            paths.subuid, entry.pw_name, account["subUid"], aliases=(str(entry.pw_uid),)
        )
        and subordinate_range_matches(
            paths.subgid, entry.pw_name, account["subGid"], aliases=(str(entry.pw_uid),)
        )
        else "drifted"
    )
    container = inspect_manager(instance, platform, entry)
    with progress.external_output():
        print(
            f"{instance_name}: account=present, subids={subids}, socket={socket_state}, "
            f"service={state}, container={container}, registration={registered}"
        )


def status(
    instance_name: str,
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    paths: HostPaths | None = None,
    progress: Progress | None = None,
) -> None:
    """Print the account, service and registration state of one instance."""
    with progress_task("runnerctl status", "Inspecting Runner status", progress) as current:
        _status_impl(
            instance_name, instance, platform, paths=paths or DEFAULT_PATHS, progress=current
        )


def purge(
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    paths: HostPaths | None = None,
    progress: Progress | None = None,
) -> bool:
    """Retire the declared public policy while retaining registration and data."""
    from . import retirement

    with progress_task("runnerctl purge", "Retiring Runner", progress):
        return retirement.purge(instance, platform, paths=paths or DEFAULT_PATHS)


def remove(
    name: str,
    instance: dict[str, Any],
    platform: dict[str, str],
    *,
    paths: HostPaths | None = None,
    yes: bool,
    keep_gitlab: bool,
    sleep: Callable[[float], None] | None = None,
    signaller: Callable[[int, int, Callable[[int], bool]], None] | None = None,
) -> Literal["removed", "unchanged", "preview"]:
    """Remove instance `name` completely; without `yes`, only preview the removal."""
    from . import removal

    return removal.remove(
        name,
        instance,
        platform,
        paths=paths or DEFAULT_PATHS,
        yes=yes,
        keep_gitlab=keep_gitlab,
        pause=sleep or removal.sleep,
        signaller=signaller or removal.signal_process,
    )


def prune_images(instance: dict[str, Any], platform: dict[str, str]) -> str:
    """Remove the images of the instance's store that it does not declare; return the result."""
    from . import pruning

    return pruning.prune_images(instance, platform)


def prune_volumes(
    instance: dict[str, Any], platform: dict[str, str], *, idle_minutes: int | None = None
) -> str:
    """Remove the cache volume pairs that no job changed for the idle time; return the result."""
    from . import pruning

    return pruning.prune_volumes(instance, platform, idle_minutes or pruning.IDLE_MINUTES)
