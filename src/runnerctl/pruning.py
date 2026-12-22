"""Remove the images of one Runner store that the instance does not declare.

The declared images are the manager image, the validation image and the
default job image. The helper images of the manager version stay as well.
An image that a container uses, or that has child images, stays. Each other
image goes without `--force`, so Podman keeps an image that a container starts
to use during the prune.
"""

from __future__ import annotations

import json
import pwd
import re
from typing import Any

from . import inspection, operations
from .model import RunnerError

HELPER_REPOSITORY = "registry.gitlab.com/gitlab-org/gitlab-runner/gitlab-runner-helper"

MANAGER_VERSION = re.compile(r":v([0-9]+\.[0-9]+\.[0-9]+)$")

RMI_MISSING = 1
"""`podman rmi` status: one of the references does not exist."""

RMI_IN_USE = 2
"""`podman rmi` status: a container uses the image, or it has child images."""

SKIPPED = "skipped, a job container runs"


def prune_images(instance: dict[str, Any], platform: dict[str, str]) -> str:
    """Prune the store of `instance`; return the result text after the instance name.

    Remove no image while a container other than the manager runs. Raise
    `RunnerError` if the account is missing or if `podman rmi` fails in an
    unexpected way.
    """
    account = instance["account"]
    entry = inspection.inspect_account(instance)
    if entry is None:
        raise RunnerError(f"Runner account {account['user']} does not exist")

    def podman(*argv: str) -> Any:
        result = operations.run_as(
            entry, [platform["podman"], *argv], platform=platform, capture=True, public=True
        )
        return json.loads(result.stdout or "null") or []

    manager = instance["runner"]["serviceName"]
    if any(manager not in (c.get("Names") or []) for c in podman("ps", "--format", "json")):
        return SKIPPED

    images = podman("images", "--all", "--format", "json")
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
