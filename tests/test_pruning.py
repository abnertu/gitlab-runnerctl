# pyright: standard
"""Exercise `prune-images` through the CLI with a fake Podman store behind `operations.run`."""

from __future__ import annotations

import grp
import json
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from runnerctl import cli, operations
from runnerctl.config import PLATFORMS

FIXTURES = Path(__file__).parent / "fixtures"
NODE_DIGEST = "a" * 64
POSTGRES_DIGEST = "b" * 64
NODE = f"docker.io/library/node@sha256:{NODE_DIGEST}"
NODE_TAG = "docker.io/library/node:22.22.0-bookworm"
MANAGER = "docker.io/gitlab/gitlab-runner:v18.10.1"
HELPER = "registry.gitlab.com/gitlab-org/gitlab-runner/gitlab-runner-helper"
JOB = "runner-abc123-project-7-concurrent-0-build"


def image_id(seed: str) -> str:
    return (seed * 64)[:64]


# Image IDs of the store; each is 64 hex digits, as Podman prints them.
M, N, H = image_id("1"), image_id("2"), image_id("3")
H0, M0, R, P, D, T, H10 = (image_id(s) for s in "456789a")


class PodmanStore:
    """The image store of one Runner account, with the exit codes of `man podman-rmi`."""

    def __init__(self) -> None:
        self.images: dict[str, dict] = {
            M: {"names": [MANAGER]},
            # Pulled by tag: only the digest of the declaration resolves to it.
            N: {"names": [NODE_TAG]},
            H: {"names": [f"{HELPER}:x86_64-v18.10.1"]},
            H0: {"names": [f"{HELPER}:x86_64-v18.9.0"]},
            M0: {"names": ["docker.io/gitlab/gitlab-runner:v18.9.0"]},
            R: {"names": ["docker.io/library/redis:7", "localhost/redis:mine"]},
            P: {"names": [f"docker.io/library/postgres@sha256:{POSTGRES_DIGEST}"]},
            D: {"names": []},
            T: {"names": ["docker.io/example/tool:x86_64-v18.10.1"]},
            H10: {"names": [f"{HELPER}:x86_64-v18.10.10"]},
        }
        self.digests: dict[str, str] = {NODE: N}
        self.parents: dict[str, str] = {}
        self.containers: dict[str, dict] = {
            "manager": {"name": "gitlab-runner-frontend", "image": M, "running": True}
        }
        self.after_listing: list = []
        self.commands: list[list[str]] = []

    def using(self, image: str) -> bool:
        return any(c["image"] == image for c in self.containers.values()) or any(
            parent == image for child, parent in self.parents.items() if child in self.images
        )

    def resolve(self, reference: str) -> str | None:
        if reference in self.images:
            return reference
        if self.digests.get(reference) in self.images:
            return self.digests[reference]
        return next((i for i, image in self.images.items() if reference in image["names"]), None)

    def run(self, argv, **kwargs):
        platform = PLATFORMS["arch"]
        assert argv[0] == platform["runuser"], argv
        assert kwargs.get("cwd") == "/"
        command = argv[argv.index(platform["podman"]) + 1 :]
        self.commands.append(command)
        if command == ["ps", "--format", "json"]:
            running = [
                {"Id": key, "Names": [c["name"]], "ImageID": c["image"], "State": "running"}
                for key, c in self.containers.items()
                if c["running"]
            ]
            return self.done(argv, 0, json.dumps(running))
        if command == ["images", "--all", "--format", "json"]:
            listing = [self.listed(i) for i in self.images]
            for change in self.after_listing:
                change()
            self.after_listing = []
            return self.done(argv, 0, json.dumps(listing))
        if command[:4] == ["image", "inspect", "--format", "{{.Id}}"] and len(command) == 5:
            found = self.resolve(command[4])
            if found is None:
                return self.done(argv, 125, "", "Error: image not known")
            return self.done(argv, 0, found + "\n")
        if command[:1] == ["rmi"]:
            return self.done(argv, self.rmi(command[1:]))
        raise AssertionError(f"unexpected native command: {command}")

    def listed(self, key: str) -> dict:
        names = self.images[key]["names"]
        entry = {
            "Id": key,
            "ParentId": self.parents.get(key, ""),
            "Digest": f"sha256:{key}",
            "Dangling": not names and key not in self.parents.values(),
            "Containers": sum(c["image"] == key for c in self.containers.values()),
        }
        if names:
            entry["Names"] = list(names)
        return entry

    def rmi(self, references: list[str]) -> int:
        if {"-f", "--force"} & set(references):
            for reference in references:
                found = self.resolve(reference)
                if found is not None:
                    self.containers = {
                        k: c for k, c in self.containers.items() if c["image"] != found
                    }
                    del self.images[found]
            return 0
        status = 0
        for reference in references:
            found = self.resolve(reference)
            if found is None:
                status = max(status, 1)
                continue
            names = self.images[found]["names"]
            if reference == found and len(names) > 1:
                status = max(status, 125)
            elif reference != found and len(names) > 1:
                names.remove(reference)
            elif self.using(found):
                status = max(status, 2)
            else:
                self.delete(found)
        return status

    def delete(self, image: str) -> None:
        """Delete `image`, then each parent that it leaves dangling, as libimage does."""
        del self.images[image]
        parent = self.parents.get(image)
        if parent in self.images and not self.images[parent]["names"] and not self.using(parent):
            self.delete(parent)

    @staticmethod
    def done(argv, status, stdout="", stderr=""):
        return subprocess.CompletedProcess(argv, status, stdout, stderr)


class PruneImagesTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        text = (FIXTURES / "frontend.toml").read_text()
        text = text.replace('"docker.io/library/node:22.22.0-bookworm"', f'"{NODE}"')
        text = text.replace(
            '"docker.io/library/node:*",',
            '"docker.io/library/node:*",\n  "docker.io/library/node@sha256:*",',
        )
        self.input = self.root / "frontend.toml"
        self.input.write_text(text)
        (self.root / "common.toml").write_bytes((FIXTURES / "common.toml").read_bytes())
        self.lock_path = self.root / "runner.lock"
        self.user = "gitlab-runner-frontend"
        self.entry = pwd.struct_passwd(
            (self.user, "x", 1001, 1001, "", f"/home/{self.user}", "/bin/bash")
        )
        self.accounts = {self.user: self.entry}
        self.store = PodmanStore()
        real_lock = operations.operation_lock
        self.hold_lock = lambda: real_lock(self.lock_path)

        def account(user):
            try:
                return self.accounts[user]
            except KeyError:
                raise KeyError(user) from None

        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        self.euid = enter(mock.patch.object(operations.os, "geteuid", return_value=0))
        enter(mock.patch.object(pwd, "getpwnam", side_effect=account))
        enter(mock.patch.object(pwd, "getpwuid", side_effect=KeyError("no fixture UID")))
        enter(mock.patch.object(grp, "getgrnam", side_effect=KeyError("no fixture group")))
        enter(
            mock.patch.object(
                grp, "getgrgid", return_value=grp.struct_group((self.user, "x", 1001, []))
            )
        )
        enter(mock.patch.object(os, "getgrouplist", return_value=[1001]))
        enter(mock.patch.object(operations, "run", side_effect=self.store.run))
        enter(mock.patch.object(operations, "operation_lock", side_effect=self.hold_lock))

    def invoke(self, expected: int = 0) -> tuple[str, str]:
        args = [
            "runnerctl",
            "--platform",
            "arch",
            "-c",
            str(self.input),
            "prune-images",
            "frontend",
        ]
        stdout, stderr = StringIO(), StringIO()
        with (
            mock.patch.object(sys, "argv", args),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as exited,
        ):
            cli.main_cli()
        self.assertEqual(exited.exception.code, expected, stderr.getvalue())
        return stdout.getvalue(), stderr.getvalue()

    def removals(self) -> list[list[str]]:
        return [c for c in self.store.commands if c[:1] == ["rmi"]]

    # B1
    def test_prune_keeps_the_declared_images_and_the_helper_of_the_manager_version(self):
        stdout, _ = self.invoke()
        self.assertEqual(set(self.store.images), {M, N, H})
        self.assertEqual(stdout, "frontend: pruned 7 images\n")
        self.assertTrue(all("--force" not in c and "-f" not in c for c in self.removals()))
        self.assertIn(["rmi", "docker.io/library/redis:7", "localhost/redis:mine"], self.removals())
        self.assertIn(["rmi", D], self.removals())
        stdout, _ = self.invoke()
        self.assertEqual(stdout, "frontend: unchanged\n")

    # B2
    def test_prune_skips_while_a_job_container_runs(self):
        self.store.containers["job"] = {"name": JOB, "image": R, "running": True}
        before = {k: list(v["names"]) for k, v in self.store.images.items()}
        stdout, _ = self.invoke()
        self.assertEqual(stdout, "frontend: skipped, a job container runs\n")
        self.assertEqual({k: v["names"] for k, v in self.store.images.items()}, before)
        self.assertEqual(self.removals(), [])

    def test_prune_keeps_the_image_of_a_stopped_container(self):
        self.store.containers["job"] = {"name": JOB, "image": R, "running": False}
        stdout, _ = self.invoke()
        self.assertEqual(set(self.store.images), {M, N, H, R})
        self.assertEqual(
            self.store.images[R]["names"], ["docker.io/library/redis:7", "localhost/redis:mine"]
        )
        self.assertEqual(stdout, "frontend: pruned 6 images\n")
        self.assertIn("job", self.store.containers)

    # B3
    def test_prune_counts_only_the_images_that_are_gone_after_changes_during_the_run(self):
        store = self.store
        store.parents[N] = D
        # A parent with two names keeps both: no name of it goes before Podman refuses it.
        base = image_id("b")
        store.images[base] = {"names": ["localhost/base:1", "localhost/base:2"]}
        store.parents[M] = base
        # A nameless parent of an undeclared image goes with its child, and counts.
        child, orphan = image_id("c"), image_id("d")
        store.images[child] = {"names": ["localhost/child:1"]}
        store.images[orphan] = {"names": []}
        store.parents[child] = orphan

        def changes():
            store.containers["job"] = {"name": JOB, "image": M0, "running": False}
            del store.images[P]
            store.images[R]["names"].remove("localhost/redis:mine")

        store.after_listing.append(changes)
        stdout, _ = self.invoke()
        self.assertEqual(set(store.images), {M, N, H, M0, D, base})
        self.assertEqual(store.images[base]["names"], ["localhost/base:1", "localhost/base:2"])
        self.assertIn("job", store.containers)
        # H0, H10, T, R, child and orphan are removed; P vanished, so its ID is gone as well.
        self.assertEqual(stdout, "frontend: pruned 7 images\n")

    def test_prune_stops_on_an_unexpected_rmi_failure(self):
        def changes():
            self.store.images[D]["names"] = ["localhost/a:1", "localhost/b:1"]

        self.store.after_listing.append(changes)
        _, stderr = self.invoke(expected=1)
        self.assertIn(f"runnerctl: podman rmi failed with exit code 125 for image {D}", stderr)
        self.assertIn(D, self.store.images)

    # B4
    def test_prune_fails_without_the_account_and_never_creates_it(self):
        self.accounts.clear()
        _, stderr = self.invoke(expected=1)
        self.assertEqual(
            stderr, "runnerctl: Runner account gitlab-runner-frontend does not exist\n"
        )
        self.assertEqual(self.store.commands, [])
        self.assertEqual(self.accounts, {})

    def test_prune_requires_root(self):
        self.euid.return_value = 1000
        _, stderr = self.invoke(expected=1)
        self.assertEqual(stderr, "runnerctl: this command must run as root\n")
        self.assertEqual(self.store.commands, [])

    def test_prune_fails_while_another_operation_holds_the_lock(self):
        with self.hold_lock():
            _, stderr = self.invoke(expected=1)
        self.assertEqual(
            stderr,
            f"runnerctl: another Runner operation is already running (lock {self.lock_path})\n",
        )
        self.assertEqual(self.store.commands, [])


if __name__ == "__main__":
    unittest.main()
