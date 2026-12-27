"""Remove the images and the cache volumes of one Runner store that no job needs.

`prune_images` keeps the manager image, the validation image, the default job
image and the helper images of the manager version. An image that a container
uses, or that has child images, stays. Each other image goes.

`prune_volumes` removes each pair of GitLab cache volumes, `/builds` and
`/cache`, that no job changed for the idle time.

Nothing goes with `--force`, so Podman keeps what a container starts to use
during the prune.
"""

from __future__ import annotations

import json
import pwd
import re
import time
from typing import Any

from . import inspection, operations
from .model import RunnerError

HELPER_REPOSITORY = "registry.gitlab.com/gitlab-org/gitlab-runner/gitlab-runner-helper"

MANAGER_VERSION = re.compile(r":v([0-9]+\.[0-9]+\.[0-9]+)$")

RMI_MISSING = 1
"""`podman rmi` status: one of the references does not exist."""

RMI_IN_USE = 2
"""`podman rmi` status: a container uses the image, or it has child images."""

VOLUME_IN_USE = 2
"""`podman volume rm` status: a container uses the volume."""

SKIPPED = "skipped, a job container runs"

IDLE_MINUTES = 14 * 24 * 60
"""The default idle time of a pair of cache volumes."""

CACHE_VOLUME = re.compile(r"(runner-[0-9a-f]{32})-cache-[0-9a-f]{32}(-protected)?")
"""A GitLab Runner cache volume; the groups form the key of its pair."""

FIND_TIMEOUT = operations.PULL_TIMEOUT
"""Seconds for one walk of a pair; a pair can hold about a million entries."""


def _store(instance: dict[str, Any], platform: dict[str, str]):
    """The Runner account and a JSON Podman call as that account.

    Raise `RunnerError` if the account is missing; never create it.
    """
    entry = inspection.inspect_account(instance)
    if entry is None:
        raise RunnerError(f"Runner account {instance['account']['user']} does not exist")

    def podman(*argv: str) -> Any:
        result = operations.run_as(
            entry, [platform["podman"], *argv], platform=platform, capture=True, public=True
        )
        return json.loads(result.stdout or "null") or []

    return entry, podman


def _job_runs(instance: dict[str, Any], podman: Any) -> bool:
    """Whether a container other than the manager runs in the store."""
    manager = instance["runner"]["serviceName"]

    return any(manager not in (c.get("Names") or []) for c in podman("ps", "--format", "json"))


def prune_images(instance: dict[str, Any], platform: dict[str, str]) -> str:
    """Prune the images of `instance`; return the result text after the instance name.

    Remove no image while a container other than the manager runs. Raise
    `RunnerError` if the account is missing or if `podman rmi` fails in an
    unexpected way.
    """
    entry, podman = _store(instance, platform)
    if _job_runs(instance, podman):
        return SKIPPED

    # Podman lists an image with several names once for each name; keep one entry.
    images = list(
        {image["Id"]: image for image in podman("images", "--all", "--format", "json")}.values()
    )
    declared = _declared(instance)
    kept = {_image_id(entry, platform, reference) for reference in declared} - {None}
    helper = _helper_pattern(instance["runner"]["managerImage"])
    # `podman rmi` untags a name of an image in use before it refuses the last one.
    parents = {image.get("ParentId") for image in images}
    undeclared: set[str] = set()
    for image in images:
        names: list[str] = image.get("Names") or []
        if (
            image["Id"] in kept
            or set(names) & declared
            or any(helper.fullmatch(name) for name in names)
        ):
            continue

        undeclared.add(image["Id"])
        if not image.get("Containers") and image["Id"] not in parents:
            _remove(entry, platform, image["Id"], names)

    # Podman also deletes a parent that a removal leaves dangling; count every ID that is gone.
    remaining = {image["Id"] for image in podman("images", "--all", "--format", "json")}
    removed = len(undeclared - remaining)

    return f"pruned {removed} images" if removed else "unchanged"


def _declared(instance: dict[str, Any]) -> set[str]:
    runner = instance["runner"]
    return {runner["managerImage"], runner["defaultJobImage"], instance["validation"]["image"]}


def _helper_pattern(manager_image: str) -> re.Pattern[str]:
    match = MANAGER_VERSION.search(manager_image)
    if match is None:
        raise RunnerError(f"manager image has no version tag: {manager_image}")

    return re.compile(re.escape(HELPER_REPOSITORY) + r":[A-Za-z0-9._-]*-v" + re.escape(match[1]))


def _image_id(entry: pwd.struct_passwd, platform: dict[str, str], reference: str) -> str | None:
    """The ID of `reference` in the store, or `None` if the store does not hold it."""
    result = operations.run_as(
        entry,
        [platform["podman"], "image", "inspect", "--format", "{{.Id}}", reference],
        platform=platform,
        capture=True,
        check=False,
    )

    return result.stdout.strip() or None if result.returncode == 0 else None


def _remove(
    entry: pwd.struct_passwd, platform: dict[str, str], image: str, names: list[str]
) -> None:
    """Remove `image` by all its names, or by ID without a name.

    Accept a missing reference, an image in use and an image with child images.
    """
    result = operations.run_as(
        entry,
        [platform["podman"], "rmi", *(names or [image])],
        platform=platform,
        capture=True,
        check=False,
        public=True,
        expected=(0, RMI_MISSING, RMI_IN_USE),
    )
    if result.returncode not in (0, RMI_MISSING, RMI_IN_USE):
        raise RunnerError(f"podman rmi failed with exit code {result.returncode} for image {image}")


def prune_volumes(
    instance: dict[str, Any], platform: dict[str, str], idle_minutes: int = IDLE_MINUTES
) -> str:
    """Remove the cache volume pairs of `instance` that no job changed for `idle_minutes`.

    Return the result text after the instance name. Remove no volume while a
    container other than the manager runs. Raise `RunnerError` if the account
    is missing, if a pair cannot be read, or if `podman volume rm` fails in an
    unexpected way.
    """
    entry, podman = _store(instance, platform)
    if _job_runs(instance, podman):
        return SKIPPED

    pairs: dict[str, list[dict[str, Any]]] = {}
    for volume in podman("volume", "ls", "--format", "json"):
        match = CACHE_VOLUME.fullmatch(volume["Name"])
        if match is not None:
            pairs.setdefault(match[1] + (match[2] or ""), []).append(volume)

    cutoff = int(time.time()) - idle_minutes * 60
    idle = [
        [volume["Name"] for volume in volumes]
        for key, volumes in pairs.items()
        if _idle(entry, platform, podman, key, volumes, cutoff)
    ]
    for names in idle:
        for name in names:
            _remove_volume(entry, platform, name)

    remaining = {volume["Name"] for volume in podman("volume", "ls", "--format", "json")}
    removed = sum(name not in remaining for names in idle for name in names)

    return f"pruned {removed} volumes" if removed else "unchanged"


def _idle(
    entry: pwd.struct_passwd,
    platform: dict[str, str],
    podman: Any,
    key: str,
    volumes: list[dict[str, Any]],
    cutoff: int,
) -> bool:
    """Whether no entry of the pair changed after `cutoff`; `False` if a volume vanished.

    Raise `RunnerError` if `find` fails and prints no newer entry while every
    volume of the pair still exists.

    The walk runs as the Runner account in its user namespace, so it reads
    the files of its sub-UIDs and follows no symlink.
    """
    result = operations.run_as(
        entry,
        [
            platform["podman"],
            "unshare",
            platform["find"],
            "-P",
            *(volume["Mountpoint"] for volume in volumes),
            "-ignore_readdir_race",
            "-newerct",
            f"@{cutoff}",
            "-print",
            "-quit",
        ],
        platform=platform,
        capture=True,
        check=False,
        timeout=FIND_TIMEOUT,
    )
    if result.stdout.strip():
        # A newer entry proves a use, even if another entry was unreadable.
        return False

    if result.returncode == 0:
        return True

    names = {volume["Name"] for volume in volumes}
    if names - {volume["Name"] for volume in podman("volume", "ls", "--format", "json")}:
        return False

    raise RunnerError(f"cannot read the cache volumes of {key}")


def _remove_volume(entry: pwd.struct_passwd, platform: dict[str, str], name: str) -> None:
    """Remove the volume `name`; accept a missing volume and a volume in use."""
    result = operations.run_as(
        entry,
        [platform["podman"], "volume", "rm", name],
        platform=platform,
        capture=True,
        check=False,
        public=True,
        expected=(0, RMI_MISSING, VOLUME_IN_USE),
    )
    if result.returncode not in (0, RMI_MISSING, VOLUME_IN_USE):
        raise RunnerError(
            f"podman volume rm failed with exit code {result.returncode} for volume {name}"
        )
