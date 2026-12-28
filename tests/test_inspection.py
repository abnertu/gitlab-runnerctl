# pyright: standard
"""Exercise static previews through the CLI with isolated policy and metadata."""

from __future__ import annotations

import builtins
import grp
import io
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from runnerctl import cli, inspection, operations
from runnerctl.config import PLATFORMS, HostPaths, load_instances
from runnerctl.model import gitlab_hostname, render_registration_template, render_service

FIXTURES = Path(__file__).parent / "fixtures"


class InspectionCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.uid = os.getuid() or 1001
        self.gid = os.getgid() if os.getuid() else 1001
        self.input = self.root / "frontend.toml"
        content = (FIXTURES / "frontend.toml").read_text()
        self.input.write_text(re.sub(r"(?m)^uid = \d+$", f"uid = {self.uid}", content))
        (self.root / "common.toml").write_bytes((FIXTURES / "common.toml").read_bytes())
        self.instance = load_instances([self.input])["frontend"]
        account = self.instance["account"]
        self.user = account["user"]
        self.entry = pwd.struct_passwd(
            (self.user, "x", self.uid, self.gid, "", account["home"], "/bin/bash")
        )
        self.paths = HostPaths(
            self.root / "subuid",
            self.root / "subgid",
            self.root / "run",
            self.root / "homes",
            self.root / "proc",
        )
        self.home = self.paths.home_root / self.user
        self.platform = PLATFORMS["arch"] | {
            "caAnchorDirectory": str(self.root / "anchors"),
            "containerCertsDirectory": str(self.root / "certs"),
        }
        self.lock_path = self.root / "runner.lock"
        self.real_lock = operations.operation_lock
        self.real_info = inspection.path_info
        self.root_owned: set[Path] = set()
        self.command = ""
        self.present = False
        self.private = self.home / "gitlab-runner/config/config.toml"
        self.private_marker = b"fixture-only-private-registration"
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(operations, "DEFAULT_PATHS", self.paths))
        stack.enter_context(
            mock.patch.object(inspection, "path_info", side_effect=self.system_info)
        )
        stack.enter_context(mock.patch.object(cli, "platform_paths", return_value=self.platform))
        stack.enter_context(mock.patch.object(operations.os, "geteuid", return_value=0))
        self.account_lookup = stack.enter_context(
            mock.patch.object(inspection.pwd, "getpwnam", side_effect=self.account)
        )
        stack.enter_context(
            mock.patch.object(
                inspection.pwd, "getpwuid", side_effect=KeyError("unused fixture UID")
            )
        )
        stack.enter_context(
            mock.patch.object(
                inspection.grp, "getgrnam", side_effect=KeyError("missing fixture group")
            )
        )
        stack.enter_context(
            mock.patch.object(
                inspection.grp,
                "getgrgid",
                return_value=grp.struct_group((self.user, "x", self.gid, [])),
            )
        )
        stack.enter_context(
            mock.patch.object(inspection.os, "getgrouplist", return_value=[self.gid])
        )
        self.native = stack.enter_context(
            mock.patch.object(
                operations,
                "run",
                side_effect=AssertionError("native command during static inspection"),
            )
        )
        stack.enter_context(mock.patch.object(operations, "operation_lock", side_effect=self.lock))
        for name in ("run_as", "registration_metadata", "ensure_account"):
            stack.enter_context(
                mock.patch.object(
                    operations, name, side_effect=AssertionError(f"unexpected {name}")
                )
            )

    def system_info(self, path):
        info = self.real_info(path)
        if info is not None and path in (self.paths.subuid, self.paths.subgid, *self.root_owned):
            # Unprivileged tests simulate root-owned system files.
            fields = list(info)
            fields[4] = 0

            return os.stat_result(fields)

        return info

    def lock(self):
        self.assertIn(self.command, {"reconcile", "purge"})
        return self.real_lock(self.lock_path)

    def account(self, user):
        self.assertEqual(user, self.user)
        if not self.present:
            raise KeyError(user)

        return self.entry

    def owned(self, path, body=None, mode=0o700):
        path.parent.mkdir(parents=True, exist_ok=True)
        if body is None:
            path.mkdir(exist_ok=True)
        else:
            path.write_bytes(body)

        path.chmod(mode)
        if os.getuid() == 0:
            os.chown(path, self.uid, self.gid)

    def ready(self):
        self.present = True
        directories = [
            self.home,
            self.home / "gitlab-runner",
            self.private.parent,
            self.home / "gitlab-runner/cache",
            self.home / ".config",
            self.home / ".config/systemd",
            self.home / ".config/systemd/user",
        ]
        for path in directories:
            self.owned(path)

        for path, key in ((self.paths.subuid, "subUid"), (self.paths.subgid, "subGid")):
            value = self.instance["account"][key]
            path.write_text(f"{self.user}:{value['start']}:{value['count']}\n")

        self.owned(
            self.private.parent / "registration-template.toml",
            render_registration_template(self.instance).encode(),
            0o600,
        )
        self.unit = (
            self.home / ".config/systemd/user" / f"{self.instance['runner']['serviceName']}.service"
        )
        self.owned(self.unit, render_service(self.instance, self.platform).encode(), 0o600)
        self.owned(self.private, b"\xff" + self.private_marker, 0o600)
        self.owned(self.home / ".local/share/containers/storage", mode=0o700)
        self.owned(
            self.home / ".local/share/containers/storage/db.sql", b"fixture engine state", 0o600
        )

    def snapshot(self):
        result = {}
        for path in self.root.rglob("*"):
            info = path.lstat()
            body = (
                os.readlink(path)
                if stat.S_ISLNK(info.st_mode)
                else path.read_bytes()
                if stat.S_ISREG(info.st_mode)
                else None
            )
            result[str(path.relative_to(self.root))] = (
                info.st_mode,
                info.st_uid,
                info.st_gid,
                info.st_ino,
                info.st_mtime_ns,
                body,
            )

        return result

    def guarded_open(self, original):
        def open_public(path, *args, **kwargs):
            if isinstance(path, int):
                target = Path(os.readlink(f"/proc/self/fd/{path}"))
            else:
                target = Path(os.fsdecode(path))
                if not target.is_absolute():
                    parent = kwargs.get("dir_fd")
                    target = (
                        Path(os.readlink(f"/proc/self/fd/{parent}"))
                        if parent is not None
                        else Path.cwd()
                    ) / target

            if target == self.private:
                raise AssertionError("registration contents must never be opened during preview")

            return original(path, *args, **kwargs)

        return open_public

    def invoke(
        self, command, *, expected: int | None = 0, additional=(), json_output=True, tty=False
    ):
        self.command = command
        args = ["runnerctl", "--platform", "arch", "-c", str(self.input)]
        for path in additional:
            args.extend(["-c", str(path)])

        args.extend([command] if command == "validate" else [command, "frontend"])
        if command == "plan" and json_output:
            args.append("--json")

        stdout, stderr = StringIO(), StringIO()
        with (
            mock.patch.object(sys, "argv", args),
            mock.patch.object(builtins, "open", self.guarded_open(builtins.open)),
            mock.patch.object(io, "open", self.guarded_open(io.open)),
            mock.patch.object(os, "open", self.guarded_open(os.open)),
            mock.patch.object(stdout, "isatty", return_value=tty),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as exited,
        ):
            cli.main_cli()

        if expected is not None:
            self.assertEqual(exited.exception.code, expected, stderr.getvalue())

        self.assertNotIn(self.private_marker.decode(), stdout.getvalue() + stderr.getvalue())

        return stdout.getvalue(), stderr.getvalue()

    def test_terminal_colors_preserve_plain_text_and_json_protocols(self):
        with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=True):
            for command in ("validate", "plan"):
                with self.subTest(command=command):
                    plain, _ = self.invoke(command, json_output=False)
                    colored, _ = self.invoke(command, json_output=False, tty=True)
                    self.assertIn("\033[", colored)
                    self.assertEqual(re.sub(r"\033\[[0-9;]*m", "", colored), plain)
                    self.assertNotIn("\033", plain)
                    for disabled in ({"NO_COLOR": ""}, {"TERM": "dumb"}, {"CI": "1"}):
                        with mock.patch.dict(os.environ, disabled):
                            output, _ = self.invoke(command, json_output=False, tty=True)
                            self.assertEqual(output, plain)

            output, _ = self.invoke("plan", tty=True)
            self.assertTrue(json.loads(output))
            self.assertNotIn("\033", output)

    def test_arch_rejects_an_instance_without_ids_before_any_host_access(self):
        text = self.input.read_text()
        self.input.write_text(re.sub(r"(?m)^(uid|subordinate_id_start) = \d+\n", "", text))
        before = self.snapshot()
        for command in ("preflight", "plan", "status"):
            with self.subTest(command=command):
                _, error = self.invoke(command, expected=1)
                self.assertIn("needs uid and subordinate_id_start on arch", error)

        self.assertEqual(self.snapshot(), before)
        self.account_lookup.assert_not_called()
        self.native.assert_not_called()

    def nixos_platform(self):
        self.platform.update(
            {
                key: value
                for key, value in PLATFORMS["nixos"].items()
                if key not in ("caAnchorDirectory", "containerCertsDirectory")
            }
        )

    def on_nixos(self):
        """Drop the declared IDs and take the account from the NixOS host."""
        self.nixos_platform()
        text = self.input.read_text()
        self.input.write_text(re.sub(r"(?m)^(uid|subordinate_id_start) = \d+\n", "", text))

    def test_nixos_takes_the_uid_and_sub_ids_from_the_host(self):
        self.nixos_platform()
        self.ready()
        declared, _ = self.invoke("plan")
        self.on_nixos()
        resolved, _ = self.invoke("plan")
        self.assertEqual(json.loads(resolved), json.loads(declared))
        self.assertTrue(all(change["kind"] != "~" for change in json.loads(resolved)))

    def test_nixos_without_the_host_account_reports_it(self):
        self.on_nixos()
        before = self.snapshot()
        for command in ("preflight", "plan", "check"):
            with self.subTest(command=command):
                _, error = self.invoke(command, expected=1)
                self.assertIn(self.user, error)
                self.assertIn("services.gitlab-runnerctl.instances", error)

        output, _ = self.invoke("status")
        self.assertIn("account=missing", output)
        self.assertEqual(self.snapshot(), before)
        self.native.assert_not_called()

    def test_nixos_without_sub_ids_fails_and_status_reports_drift(self):
        self.ready()
        self.on_nixos()
        self.paths.subgid.write_text("")
        _, error = self.invoke("plan", expected=1)
        self.assertIn("services.gitlab-runnerctl.instances", error)
        self.native.side_effect = lambda argv, **_: subprocess.CompletedProcess(
            argv, 3, "inactive\n", ""
        )
        with (
            mock.patch.object(operations, "registration_metadata", return_value={}),
            mock.patch.object(operations, "inspect_manager", return_value="absent"),
        ):
            output, _ = self.invoke("status")

        self.assertIn("account=present, subids=drifted", output)

    def host_snapshot(self):
        """The fake host without the instance file that a test rewrites."""
        snapshot = self.snapshot()
        del snapshot[self.input.name]

        return snapshot

    def test_nixos_status_reports_an_unusable_host_range_as_drift(self):
        self.ready()
        self.on_nixos()
        self.native.side_effect = lambda argv, **_: subprocess.CompletedProcess(
            argv, 3, "inactive\n", ""
        )
        start = self.instance["account"]["subUid"]["start"]
        for name, allocation in (
            ("small", f"{self.user}:{start}:1000\n"),
            ("duplicate", f"{self.user}:{start}:65536\n{self.uid}:900000:65536\n"),
        ):
            with self.subTest(range=name):
                self.paths.subuid.write_text(allocation)
                with (
                    mock.patch.object(operations, "registration_metadata", return_value={}),
                    mock.patch.object(operations, "inspect_manager", return_value="absent"),
                ):
                    output, _ = self.invoke("status")

                self.assertIn("account=present, subids=drifted", output)
                self.invoke("plan", expected=1)

    def test_nixos_refuses_the_ca_and_purge_before_any_change(self):
        self.ready()
        self.on_nixos()
        before = self.host_snapshot()
        _, error = self.invoke("purge", expected=1)
        self.assertIn("purge is not available on NixOS; run remove, then drop the instance", error)
        declaration = self.input.read_text()
        (self.root / "ca.crt").write_text("certificate")
        self.input.write_text(declaration + '\n[gitlab]\nca_certificate = "ca.crt"\n')
        for command in ("plan", "reconcile"):
            with self.subTest(command=command):
                _, error = self.invoke(command, expected=1)
                self.assertIn("ca_certificate", error)

        (self.root / "ca.crt").unlink()
        self.input.write_text(declaration)
        self.assertEqual(self.host_snapshot(), before)
        self.native.assert_not_called()

    def test_clean_first_install_needs_no_packages_runtime_or_lock(self):
        before = self.snapshot()
        self.invoke("preflight")
        output, _ = self.invoke("plan")
        changes = json.loads(output)
        self.assertTrue(changes)
        self.assertTrue(all(set(change) == {"kind", "text"} for change in changes))
        self.assertTrue(any(change["kind"] == "+" for change in changes))
        self.assertTrue(
            any(change["kind"] == "-" and "deferred" in change["text"] for change in changes)
        )
        self.assertEqual(self.snapshot(), before)
        self.native.assert_not_called()

    def test_repeat_inspection_preserves_runtime_and_never_reads_registration(self):
        self.ready()
        before = self.snapshot()
        first, _ = self.invoke("plan")
        second, _ = self.invoke("plan")
        changes = json.loads(first)
        self.assertEqual(first, second)
        self.assertFalse(any(change["kind"] in {"+", "~", "!"} for change in changes))
        self.assertTrue(
            any(
                str(self.private) in change["text"] and "unobserved" in change["text"]
                for change in changes
            )
        )
        self.assertEqual(self.snapshot(), before)

    def test_plan_lists_the_removal_of_a_recorded_registry_directory(self):
        self.ready()
        directory = Path(self.platform["containerCertsDirectory"]) / gitlab_hostname(self.instance)
        record = operations.registry_record(directory)
        directory.mkdir(parents=True)
        record.write_text("fixture record\n")
        self.root_owned |= {directory, record}
        before = self.snapshot()
        output, _ = self.invoke("plan")
        self.assertIn(
            {"kind": "~", "text": f"remove registry certificate directory {directory}"},
            json.loads(output),
        )
        self.assertEqual(self.snapshot(), before)

    def recorded_directory(self, *names):
        """A root-owned registry directory with its record and `names`."""
        directory = Path(self.platform["containerCertsDirectory"]) / gitlab_hostname(self.instance)
        record = operations.registry_record(directory)
        directory.mkdir(parents=True)
        record.write_text("fixture record\n")
        self.root_owned |= {directory, record}
        for name in names:
            (directory / name).write_text("fixture content\n")
            self.root_owned.add(directory / name)

        return directory

    def planned(self):
        output, _ = self.invoke("plan")
        return json.loads(output)

    def test_plan_lists_the_registry_directory_while_the_dropped_ca_copy_remains(self):
        self.ready()
        copy = f"runnerctl-{self.instance['runner']['serviceName']}.crt"
        directory = self.recorded_directory(copy)
        changes = self.planned()
        self.assertIn(
            {"kind": "~", "text": f"remove managed public policy {directory / copy}"}, changes
        )
        self.assertIn(
            {"kind": "~", "text": f"remove registry certificate directory {directory}"}, changes
        )

    def test_plan_names_an_adapter_temporary_file_that_keeps_the_directory(self):
        self.ready()
        temporary = ".nix-adapter-" + "0" * 32
        directory = self.recorded_directory(temporary)
        changes = self.planned()
        blocker = (
            f"keep registry certificate directory {directory}:"
            f" temporary file {directory / temporary} blocks its removal"
        )
        self.assertIn({"kind": "-", "text": blocker}, changes)
        self.assertFalse(any(c["text"].startswith("remove registry") for c in changes))

    def test_plan_tolerates_a_registry_directory_removed_during_inspection(self):
        self.ready()
        directory = self.recorded_directory()
        info = self.system_info

        def remove_after_inspection(path):
            result = info(path)
            if path == directory and result is not None:
                shutil.rmtree(directory)

            return result

        with mock.patch.object(inspection, "path_info", side_effect=remove_after_inspection):
            changes = self.planned()

        self.assertFalse(any("registry certificate directory" in c["text"] for c in changes))

    def declare_ca(self):
        """Declare a CA; return its registry directory."""
        (self.root / "public.crt").write_text("fixture public certificate\n")
        self.input.write_text(
            self.input.read_text() + '\n[gitlab]\nca_certificate = "public.crt"\n'
        )

        return Path(self.platform["containerCertsDirectory"]) / gitlab_hostname(self.instance)

    def old_host(self):
        """The copies that a reconcile for `old.example` left; return both paths."""
        copy = f"runnerctl-{self.instance['runner']['serviceName']}.crt"
        directory = self.recorded_directory(copy)
        old = directory.rename(directory.with_name("old.example"))
        self.root_owned |= {old, *old.iterdir()}
        manager = self.private.parent / "certs/old.example.crt"
        self.owned(manager.parent)
        self.owned(manager, (old / copy).read_bytes(), 0o600)

        return manager, old / copy

    def test_plan_lists_the_copies_of_an_old_host(self):
        self.ready()
        manager, registry = self.old_host()
        for has_ca in (False, True):
            with self.subTest(has_ca=has_ca):
                if has_ca:
                    self.declare_ca()

                before = self.snapshot()
                texts = [change["text"] for change in self.planned() if change["kind"] == "~"]
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(
                    [text for text in texts if "old.example" in text],
                    [
                        f"remove managed public policy {manager}",
                        f"remove managed public policy {registry}",
                        f"remove registry certificate directory {registry.parent}",
                    ],
                )

        other = registry.with_name("runnerctl-other.crt")
        other.write_text("other fixture certificate\n")
        changes = self.planned()
        self.assertIn(
            {
                "kind": "-",
                "text": f"keep registry certificate directory {registry.parent}:"
                " it holds other entries",
            },
            changes,
        )
        self.assertFalse(any(c["text"].startswith("remove registry") for c in changes))

    def test_plan_keeps_the_copies_that_reconcile_keeps(self):
        self.ready()
        manager, registry = self.old_host()
        original = registry.read_bytes()

        def replace(path):
            path.write_bytes(b"\xff operator fixture certificate\n")

        def link(path):
            path.unlink()
            path.symlink_to(self.root / "common.toml")

        def hard_link(path):
            path.with_suffix(".bak").hardlink_to(path)

        def disown(path):
            self.root_owned ^= {path}

        for path in (manager, registry):
            for change in (replace, link, hard_link, disown):
                with self.subTest(path=path, change=change.__name__):
                    for copy_path in (manager, registry):
                        copy_path.unlink()
                        copy_path.write_bytes(original)

                    self.root_owned -= {manager}
                    self.root_owned |= {registry}
                    change(path)
                    texts = {c["text"]: c["kind"] for c in self.planned()}
                    path.with_suffix(".bak").unlink(missing_ok=True)
                    kept = [text for text in texts if "old.example" in text]
                    self.assertEqual(len(kept), 1, kept)
                    self.assertTrue(kept[0].startswith(f"keep CA copies {manager} and {registry}:"))
                    self.assertEqual(texts[kept[0]], "-")

    def test_plan_names_a_foreign_staging_directory_that_keeps_the_directory(self):
        self.ready()
        manager, registry = self.old_host()
        staging = operations.registry_staging(registry.parent)
        staging.mkdir()
        (staging / "operator.conf").write_text("operator fixture content\n")
        self.root_owned |= {staging, staging / "operator.conf"}
        texts = [c["text"] for c in self.planned() if "old.example" in c["text"]]
        self.assertEqual(
            texts,
            [
                f"remove managed public policy {manager}",
                f"remove managed public policy {registry}",
                f"keep registry certificate directory {registry.parent}:"
                f" staging directory {staging} blocks its removal",
            ],
        )

    def test_plan_lists_a_leftover_staging_directory_of_another_host(self):
        self.ready()
        directory = self.recorded_directory()
        staging = operations.registry_staging(directory.with_name("old.example"))
        directory.rename(staging)
        self.root_owned |= {staging, *staging.iterdir()}
        self.assertIn(
            {"kind": "~", "text": f"remove registry certificate directory {staging}"},
            self.planned(),
        )

    def test_operator_registry_directory_metadata_stops_before_any_change(self):
        directory = self.declare_ca()
        directory.mkdir(parents=True)
        record = operations.registry_record(directory)
        self.root_owned |= {directory, record}
        info = self.system_info
        cases = ((1234, 0, 0o755), (0, 1234, 0o755), (0, 0, 0o700), (0, 0, 0o700))
        for number, (uid, gid, mode) in enumerate(cases):
            if number == 3:
                # The record gives no exception.
                record.write_text("fixture record\n")

            def found(path, uid=uid, gid=gid, mode=mode):
                result = info(path)
                if result is not None and path == directory:
                    fields = list(result)
                    fields[0] = stat.S_IFDIR | mode
                    fields[4:6] = [uid, gid]

                    return os.stat_result(fields)

                return result

            self.lock_path.touch(mode=0o600)
            before = self.snapshot()
            with mock.patch.object(inspection, "path_info", side_effect=found):
                for command in ("preflight", "plan", "reconcile"):
                    with self.subTest(uid=uid, gid=gid, mode=mode, command=command):
                        _, error = self.invoke(command, expected=1)
                        self.assertIn(str(directory), error)
                        self.assertIn(f"owner {uid}:{gid} and mode {mode:04o}", error)
                        self.assertIn(f"chown 0:0 {directory}", error)
                        self.assertIn(f"chmod 0755 {directory}", error)
                        self.assertIn("or remove the directory", error)

            self.assertEqual(self.snapshot(), before)
            self.native.assert_not_called()

    def test_duplicate_numeric_allocation_blocks_both_preview_commands(self):
        self.ready()
        for path in (self.paths.subuid, self.paths.subgid):
            original = path.read_bytes()
            path.write_bytes(original + f"{self.uid}:300000:65536\n".encode())
            before = self.snapshot()
            for command in ("preflight", "plan"):
                self.invoke(command, expected=1)

            self.assertEqual(self.snapshot(), before)
            path.write_bytes(original)

    def test_invalid_marker_is_not_repaired_or_erased(self):
        self.ready()
        marker = self.private.parent / ".reconcile.pending"
        self.owned(marker, b"invalid fixture marker", 0o600)
        before = self.snapshot()
        self.invoke("preflight", expected=1)
        self.invoke("plan", expected=1)
        self.assertEqual(self.snapshot(), before)

    def test_foreign_ownership_is_rejected_even_when_running_as_root(self):
        self.ready()
        original = inspection.path_info

        def foreign_owner(path):
            info = original(path)
            if path == self.unit and info is not None:
                fields = list(info)
                fields[4] = self.uid + 1

                return os.stat_result(fields)

            return info

        before = self.snapshot()
        with mock.patch.object(inspection, "path_info", side_effect=foreign_owner):
            self.invoke("preflight", expected=1)
            self.invoke("plan", expected=1)

        self.assertEqual(self.snapshot(), before)
        self.native.assert_not_called()

    def test_foreign_system_allocations_fail_before_native_preparation(self):
        self.ready()
        original = inspection.path_info
        for target in (self.paths.subuid, self.paths.subgid):

            def foreign_owner(path, target=target):
                info = original(path)
                if path == target and info is not None:
                    fields = list(info)
                    fields[4] = self.uid

                    return os.stat_result(fields)

                return info

            self.lock_path.touch(mode=0o600)
            before = self.snapshot()
            with mock.patch.object(inspection, "path_info", side_effect=foreign_owner):
                for command in ("preflight", "plan", "reconcile"):
                    self.invoke(command, expected=1)

            self.assertEqual(self.snapshot(), before)
            self.native.assert_not_called()

    def test_owned_policy_drift_is_planned_without_overwriting_it(self):
        self.ready()
        self.unit.write_text("fixture changed public unit\n")
        before = self.snapshot()
        output, _ = self.invoke("plan")
        self.assertTrue(
            any(
                change["kind"] == "~" and str(self.unit) in change["text"]
                for change in json.loads(output)
            )
        )
        self.assertEqual(self.snapshot(), before)

    def test_valid_pending_work_is_reported_without_resuming_it(self):
        self.ready()
        marker = self.private.parent / ".trust.pending"
        self.owned(marker, b"pending\n", 0o600)
        before = self.snapshot()
        output, _ = self.invoke("plan")
        self.assertTrue(
            any(
                change["kind"] == "~" and str(marker) in change["text"]
                for change in json.loads(output)
            )
        )
        self.assertEqual(self.snapshot(), before)
        self.native.assert_not_called()

    def test_whole_set_collision_fails_before_account_observation(self):
        second = self.root / "dotnet.toml"
        content = (FIXTURES / "dotnet.toml").read_text()
        second.write_text(re.sub(r"(?m)^uid = \d+$", f"uid = {self.uid}", content))
        self.invoke("plan", expected=1, additional=[second])
        self.account_lookup.assert_not_called()

    def test_real_static_recheck_stops_reconcile_before_any_native_call(self):
        self.ready()
        self.invoke("preflight")
        sentinel = self.root / "sentinel"
        sentinel.write_text("unchanged")
        self.unit.unlink()
        self.unit.symlink_to(sentinel)
        self.lock_path.touch(mode=0o600)
        before = self.snapshot()
        _, error = self.invoke("reconcile", expected=1)
        self.assertIn("unsafe", error)
        self.assertEqual(self.snapshot(), before)
        self.native.assert_not_called()
