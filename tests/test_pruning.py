# pyright: standard
"""Exercise `prune-images` and `prune-volumes` through the CLI with a fake Podman store."""

from __future__ import annotations

import grp
import json
import os
import pwd
import subprocess
import sys
import tempfile
import time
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
HOME = "/home/gitlab-runner-frontend"
DAY = 86400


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
        # Volume name -> labels and the ctime of each entry; "" is the mount point itself.
        self.volumes: dict[str, dict] = {}
        self.after_volume_listing: list = []
        self.unreadable: set[str] = set()
        self.volume_failures: dict[str, int] = {}

    def add_volume(self, name: str, *ctimes: float, labels: bool = True) -> None:
        entries = {"": min(ctimes)} | {f"/f{i}": c for i, c in enumerate(ctimes)}
        cache = {
            "com.gitlab.gitlab-runner.managed": "true",
            "com.gitlab.gitlab-runner.type": "cache",
        }
        self.volumes[name] = {"labels": cache if labels else {}, "entries": entries}

    @staticmethod
    def mountpoint(name: str) -> str:
        return f"{HOME}/.local/share/containers/storage/volumes/{name}/_data"

    def using(self, image: str) -> bool:
        return any(c.get("image") == image for c in self.containers.values()) or any(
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
        assert argv[0] == platform["setpriv"], argv
        assert kwargs.get("cwd") == "/"
        command = argv[argv.index(platform["podman"]) + 1 :]
        self.commands.append(command)
        if command == ["ps", "--format", "json"]:
            running = [
                {"Id": key, "Names": [c["name"]], "ImageID": c.get("image", ""), "State": "running"}
                for key, c in self.containers.items()
                if c["running"]
            ]
            return self.done(argv, 0, json.dumps(running))

        if command[0] in ("volume", "unshare"):
            return self.volume_command(argv, command)

        return self.image_command(argv, command)

    def image_command(self, argv, command: list[str]):
        if command == ["images", "--all", "--format", "json"]:
            # Podman lists an image with several names once for each name.
            listing = [self.listed(i) for i in self.images for _ in self.images[i]["names"] or [i]]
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

    def volume_command(self, argv, command: list[str]):
        if command == ["volume", "ls", "--format", "json"]:
            listing = [
                {
                    "Name": name,
                    "Driver": "local",
                    "Mountpoint": self.mountpoint(name),
                    "CreatedAt": "2026-12-01T00:00:00Z",
                    "Labels": volume["labels"],
                    "Scope": "local",
                }
                for name, volume in self.volumes.items()
            ]
            for change in self.after_volume_listing:
                change()

            self.after_volume_listing = []

            return self.done(argv, 0, json.dumps(listing))

        if command[:2] == ["unshare", PLATFORMS["arch"]["find"]]:
            return self.find(argv, command[2:])

        if command[:2] == ["volume", "rm"]:
            return self.done(argv, self.volume_rm(command[2:]))

        raise AssertionError(f"unexpected native command: {command}")

    def find(self, argv, args: list[str]):
        """Answer `find -P <start>... -ignore_readdir_race -newerct @<cutoff> -print -quit`."""
        assert args[0] == "-P", args
        tail = ["-ignore_readdir_race", "-newerct"]
        split = args.index(tail[0])
        starts, rest = args[1:split], args[split:]
        assert rest[:2] == tail and rest[2].startswith("@") and rest[3:] == ["-print", "-quit"]
        cutoff = float(rest[2][1:])
        status, errors = 0, ""
        for start in starts:
            name = start.split("/volumes/")[1].removesuffix("/_data")
            if name not in self.volumes or start in self.unreadable:
                status, errors = 1, errors + f"find: '{start}': failed\n"
                continue

            for entry, ctime in self.volumes[name]["entries"].items():
                if ctime > cutoff:
                    return self.done(argv, status, start + entry + "\n", errors)

        return self.done(argv, status, "", errors)

    def volume_rm(self, names: list[str]) -> int:
        if {"-f", "--force"} & set(names):
            for name in names:
                self.volumes.pop(name, None)
                self.containers = {
                    k: c for k, c in self.containers.items() if name not in c.get("volumes", ())
                }

            return 0

        assert len(names) == 1, names
        name = names[0]
        if name in self.volume_failures:
            return self.volume_failures[name]

        if name not in self.volumes:
            return 1

        if any(name in c.get("volumes", ()) for c in self.containers.values()):
            return 2

        del self.volumes[name]

        return 0

    def listed(self, key: str) -> dict:
        names = self.images[key]["names"]
        entry = {
            "Id": key,
            "ParentId": self.parents.get(key, ""),
            "Digest": f"sha256:{key}",
            "Dangling": not names and key not in self.parents.values(),
            "Containers": sum(c.get("image") == key for c in self.containers.values()),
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
                        k: c for k, c in self.containers.items() if c.get("image") != found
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


class PruneCase(unittest.TestCase):
    command = ""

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

    def invoke(self, *flags: str, expected: int = 0) -> tuple[str, str]:
        args = ["runnerctl", "--platform", "arch", "-c", str(self.input)]
        args += [self.command, "frontend", *flags]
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


class PruneImagesTests(PruneCase):
    command = "prune-images"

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


def volume(runner: str, path: str, protected: bool = True) -> str:
    """A cache volume name in the format of GitLab Runner 18."""
    return f"runner-{runner * 32}-cache-{path * 32}" + ("-protected" if protected else "")


class PruneVolumesTests(PruneCase):
    command = "prune-volumes"

    def setUp(self) -> None:
        super().setUp()
        now = time.time()
        self.old, self.young = now - 15 * DAY, now - DAY
        store = self.store
        # (a) an idle protected pair, and (b) the unprotected pair of the same runner hash.
        self.a = [volume("1", "c"), volume("1", "b")]
        for name in self.a:
            store.add_volume(name, self.old, self.old)

        self.b = [volume("1", "c", False), volume("1", "b", False)]
        store.add_volume(self.b[0], self.old)
        store.add_volume(self.b[1], self.old, self.young)
        # (c) one idle volume and one young volume of a pair.
        self.c = [volume("2", "c"), volume("2", "b")]
        store.add_volume(self.c[0], self.old)
        store.add_volume(self.c[1], self.young)
        # (d) an idle pair that a stopped container uses.
        self.d = [volume("3", "c"), volume("3", "b")]
        for name in self.d:
            store.add_volume(name, self.old)

        store.containers["stopped"] = {"name": JOB, "volumes": list(self.d), "running": False}
        # (e) a single idle cache volume without labels, and (f) a labeled volume of another name.
        self.e = [volume("4", "c")]
        store.add_volume(self.e[0], self.old, labels=False)
        self.f = "gitlab-runner-cache-old"
        store.add_volume(self.f, self.old)
        # (g) a pair one hour short of 14 days old stays under the default, and
        # (h) a pair one hour past 14 days old goes.
        self.g = [volume("7", "c"), volume("7", "b")]
        for name in self.g:
            store.add_volume(name, now - 14 * DAY + 3600)

        self.h = [volume("8", "c"), volume("8", "b")]
        for name in self.h:
            store.add_volume(name, now - 14 * DAY - 3600)

    def removals(self) -> list[list[str]]:
        return [c for c in self.store.commands if c[:2] == ["volume", "rm"]]

    def remaining(self) -> set[str]:
        return set(self.store.volumes)

    # B1
    def test_prune_removes_the_cache_pairs_that_no_job_used_for_14_days(self):
        everything = self.remaining()
        stdout, _ = self.invoke()
        self.assertEqual(self.remaining(), everything - set(self.a) - set(self.e) - set(self.h))
        self.assertEqual(stdout, "frontend: pruned 5 volumes\n")
        self.assertIn("stopped", self.store.containers)
        self.assertTrue(all("--force" not in c and "-f" not in c for c in self.removals()))
        stdout, _ = self.invoke()
        self.assertEqual(stdout, "frontend: unchanged\n")

    def test_prune_takes_the_idle_time_in_minutes(self):
        now = time.time()
        store = self.store
        store.volumes.clear()
        store.containers.pop("stopped")
        idle, used = [volume("5", "c"), volume("5", "b")], [volume("6", "c"), volume("6", "b")]
        for name in idle:
            store.add_volume(name, now - 180)

        for name in used:
            store.add_volume(name, now - 180, now - 60)

        stdout, _ = self.invoke("--idle-minutes", "2")
        self.assertEqual(self.remaining(), set(used))
        self.assertEqual(stdout, "frontend: pruned 2 volumes\n")

    # B2
    def test_prune_skips_while_a_job_container_runs(self):
        everything = self.remaining()
        self.store.containers["job"] = {"name": JOB, "volumes": [], "running": True}
        stdout, _ = self.invoke()
        self.assertEqual(stdout, "frontend: skipped, a job container runs\n")
        self.assertEqual(self.remaining(), everything)
        self.assertEqual(self.removals(), [])

    # B3
    def test_prune_skips_a_pair_whose_volume_vanishes_during_the_run(self):
        everything = self.remaining()

        def vanish():
            del self.store.volumes[self.a[0]]

        self.store.after_volume_listing.append(vanish)
        stdout, _ = self.invoke()
        self.assertEqual(self.remaining(), everything - {self.a[0]} - set(self.e) - set(self.h))
        self.assertEqual(stdout, "frontend: pruned 3 volumes\n")

    def test_prune_fails_before_any_removal_when_a_pair_cannot_be_read(self):
        everything = self.remaining()
        self.store.unreadable.add(self.store.mountpoint(self.c[1]))
        _, stderr = self.invoke(expected=1)
        self.assertIn(f"runner-{'2' * 32}-protected", stderr)
        self.assertEqual(self.remaining(), everything)
        self.assertEqual(self.removals(), [])

    def test_prune_keeps_a_pair_with_a_newer_entry_beside_an_unreadable_one(self):
        everything = self.remaining()
        self.store.unreadable.add(self.store.mountpoint(self.c[0]))
        stdout, _ = self.invoke()
        self.assertEqual(self.remaining(), everything - set(self.a) - set(self.e) - set(self.h))
        self.assertEqual(stdout, "frontend: pruned 5 volumes\n")

    def test_prune_stops_on_an_unexpected_volume_rm_failure(self):
        self.store.volume_failures[self.e[0]] = 125
        _, stderr = self.invoke(expected=1)
        self.assertIn(f"podman volume rm failed with exit code 125 for volume {self.e[0]}", stderr)
        self.assertIn(self.e[0], self.remaining())

    # B4
    def test_prune_fails_without_the_account(self):
        self.accounts.clear()
        _, stderr = self.invoke(expected=1)
        self.assertEqual(
            stderr, "runnerctl: Runner account gitlab-runner-frontend does not exist\n"
        )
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
