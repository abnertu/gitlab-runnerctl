# pyright: standard
#!/usr/bin/env python3

from __future__ import annotations

import copy
import ctypes
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from nix_adapter import ensure_subordinate_range

from runnerctl import cli, inspection, operations
from runnerctl.config import PLATFORMS, HostPaths, load_instances
from runnerctl.model import gitlab_hostname, validate_instances

FIXTURES = Path(__file__).parent / "fixtures"
INSTANCE_FILES = [FIXTURES / "frontend.toml", FIXTURES / "dotnet.toml"]
REAL_LIBC = ctypes.CDLL(None, use_errno=True)


class RunnerControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Operations look their collaborators up in this module; patch it.
        cls.runnerctl = operations

        cls.instances = load_instances(INSTANCE_FILES)
        cls.platform = PLATFORMS["arch"]

    def test_host_configuration_is_valid(self) -> None:
        validate_instances(self.instances)

    def test_empty_configuration_is_valid(self) -> None:
        validate_instances({})

    def test_operation_lock_serializes_instances(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "runner.lock"
            with (
                self.runnerctl.operation_lock(path),
                self.assertRaisesRegex(self.runnerctl.RunnerError, "another Runner"),
                self.runnerctl.operation_lock(path),
            ):
                self.fail("acquired twice")

            with self.runnerctl.operation_lock(path):
                pass

    def test_timeout_does_not_echo_arguments_or_output(self) -> None:
        with (
            mock.patch.object(
                self.runnerctl.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(["fake", "private"], 1, output="private"),
            ),
            self.assertRaises(self.runnerctl.RunnerError) as raised,
        ):
            self.runnerctl.run(["fake", "private"], timeout=1)

        self.assertNotIn("private", str(raised.exception))

    def test_cli_accepts_no_token_argument(
        self,
    ) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "runnerctl",
                "--config",
                str(INSTANCE_FILES[0]),
                "--help",
            ],
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        )

        self.assertNotIn("--token", result.stdout)

    def test_progress_boundaries_use_static_labels_and_mark_failures(self) -> None:
        output = StringIO()
        instance = self.instances["frontend"]
        platform = self.platform
        with redirect_stderr(output):
            with (
                mock.patch.object(
                    self.runnerctl,
                    "check_prerequisites",
                    side_effect=self.runnerctl.RunnerError("synthetic secret"),
                ),
                self.assertRaises(self.runnerctl.RunnerError),
            ):
                self.runnerctl.check("frontend", instance, platform)

            with mock.patch.object(self.runnerctl, "_reconcile_impl", return_value=False):
                self.runnerctl.reconcile(instance, platform)

            with mock.patch.object(self.runnerctl, "_register_impl"):
                self.runnerctl.register(instance, platform)

            with mock.patch.object(self.runnerctl, "_verify_impl"):
                self.runnerctl.verify(instance, platform)

            with mock.patch.object(self.runnerctl, "_status_impl"):
                self.runnerctl.status("frontend", instance, platform)

        rendered = output.getvalue()
        self.assertIn("[failed] Running check", rendered)
        self.assertIn("[done] Reconciling Runner", rendered)
        self.assertIn("[done] Registering Runner", rendered)
        self.assertIn("[done] Verifying Runner", rendered)
        self.assertIn("[done] Inspecting Runner status", rendered)
        self.assertNotIn("synthetic secret", rendered)
        self.assertNotIn(instance["gitlab"]["url"], rendered)

    def test_overlapping_subordinate_ids_are_rejected(self) -> None:
        instances = copy.deepcopy(self.instances)
        instances["dotnet"]["account"]["subUid"]["start"] = 165536
        instances["dotnet"]["account"]["subGid"]["start"] = 165536
        with self.assertRaisesRegex(self.runnerctl.RunnerError, "overlapping subUid"):
            validate_instances(instances)

    def test_short_subordinate_id_ranges_are_rejected(self) -> None:
        instances = copy.deepcopy(self.instances)
        instances["frontend"]["account"]["subUid"]["count"] = 65535
        with self.assertRaisesRegex(self.runnerctl.RunnerError, "at least 65536"):
            validate_instances(instances)

    def test_gitlab_health_url_must_use_the_coordinator_hostname(self) -> None:
        instances = copy.deepcopy(self.instances)
        instances["frontend"]["gitlab"]["healthUrl"] = "https://other.example/health"
        with self.assertRaisesRegex(self.runnerctl.RunnerError, "same HTTPS hostname"):
            validate_instances(instances)

    def test_default_job_image_must_match_the_allowlist(self) -> None:
        instances = copy.deepcopy(self.instances)
        instances["frontend"]["runner"]["allowedImages"] = ["docker.io/library/python:*"]
        with self.assertRaisesRegex(self.runnerctl.RunnerError, "match allowedImages"):
            validate_instances(instances)

    def test_required_interface_is_optional_and_not_vpn_specific(self) -> None:
        instances = copy.deepcopy(self.instances)
        instances["frontend"]["network"]["requiredInterface"] = None
        validate_instances(instances)

    def test_registered_config_preserves_registration_metadata(self) -> None:
        instance = self.instances["frontend"]
        test_value = "test-only-value"
        metadata = {
            "id": "42",
            "token": test_value,
            "token_obtained_at": "2026-01-02T03:04:05Z",
        }
        rendered = self.runnerctl.render_config(instance, metadata)
        self.assertIn(f'token = "{test_value}"', rendered)
        self.assertIn("id = 42", rendered)
        self.assertIn("token_obtained_at = 2026-01-02T03:04:05Z", rendered)
        self.assertIn('host = "unix:///run/podman/podman.sock"', rendered)
        self.assertIn("privileged = false", rendered)

    def test_registered_config_uses_the_managed_ca_when_declared(self) -> None:
        instance = copy.deepcopy(self.instances["frontend"])
        instance["gitlab"]["caCertificate"] = "/nix/store/public-runner-ca.crt"
        instance["artifacts"]["configPolicy"]["caLine"] = (
            '  tls-ca-file = "/etc/gitlab-runner/certs/gitlab.example.crt"\n'
        )

        rendered = self.runnerctl.render_config(instance, {"token": "test-only-value"})

        self.assertIn(
            'tls-ca-file = "/etc/gitlab-runner/certs/gitlab.example.crt"',
            rendered,
        )

    def test_empty_service_allowlist_rejects_every_service(self) -> None:
        # GitLab Runner allows any service when allowed_services is empty.
        metadata = {"token": "test-only-value"}
        for name, limit in (("frontend", 0), ("dotnet", None)):
            instance = self.instances[name]
            for rendered in (
                self.runnerctl.render_registration_template(instance),
                self.runnerctl.render_config(instance, metadata),
            ):
                docker = tomllib.loads(rendered)["runners"][0]["docker"]
                with self.subTest(name=name, rendered=rendered[:12]):
                    self.assertEqual(docker.get("services_limit"), limit)

    def test_service_resources_render_in_the_docker_section(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copy(FIXTURES / "common.toml", root)
            text = (
                (FIXTURES / "frontend.toml")
                .read_text()
                .replace("[runner]", '[runner]\nservice_cpus = "1"\nservice_memory = "512m"')
            )
            (root / "frontend.toml").write_text(text)
            instance = load_instances([root / "frontend.toml"])["frontend"]

        for rendered in (
            self.runnerctl.render_registration_template(instance),
            self.runnerctl.render_config(instance, {"token": "test-only-value"}),
        ):
            docker = tomllib.loads(rendered)["runners"][0]["docker"]
            with self.subTest(rendered=rendered[:12]):
                self.assertEqual(docker.get("service_cpus"), "1")
                self.assertEqual(docker.get("service_memory"), "512m")

    def test_registration_metadata_rejects_multiple_runners(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text('[[runners]]\ntoken = "one"\n[[runners]]\ntoken = "two"\n')
            with self.assertRaisesRegex(self.runnerctl.RunnerError, "multiple registrations"):
                self.runnerctl.registration_metadata(config)

    def test_registration_metadata_rejects_incomplete_runner(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text('[[runners]]\nname = "incomplete"\n')
            with self.assertRaisesRegex(self.runnerctl.RunnerError, "incomplete"):
                self.runnerctl.registration_metadata(config)

    def test_registration_metadata_ignores_tokens_outside_a_runner_block(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text('token = "orphaned-marker"\n')

            self.assertEqual(self.runnerctl.registration_metadata(config), {})

    def test_registration_metadata_is_scoped_and_round_trips(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(
                'token = "outside"\n[[runners]]\nid = 42\ntoken = "inside\\"quoted"\ntoken_obtained_at = 2026-01-02T03:04:05Z\n[runners.docker]\ntoken = "nested"\n'
            )
            metadata = self.runnerctl.registration_metadata(path)
            self.assertEqual(metadata["token"], 'inside"quoted')
            path.write_text(self.runnerctl.render_config(self.instances["frontend"], metadata))
            self.assertEqual(self.runnerctl.registration_metadata(path), metadata)

    def test_invalid_registration_is_redacted_and_not_rewritten(self):
        for body in (
            'token = "private"\ntoken = "private"',
            'id = true\ntoken = "private"',
            "token = 123",
            'token = "private"\ntoken_expires_at = "private"',
        ):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.toml"
                content = "[[runners]]\n" + body
                path.write_text(content)
                with self.assertRaises(self.runnerctl.RunnerError) as raised:
                    self.runnerctl.registration_metadata(path)

                self.assertNotIn("private", str(raised.exception))
                self.assertEqual(path.read_text(), content)

    def test_reconcile_checks_prerequisites_before_mutating_accounts(self) -> None:
        instance = self.instances["frontend"]
        with (
            mock.patch.object(self.runnerctl, "require_root"),
            mock.patch.object(self.runnerctl, "inspect_policy", return_value=[]),
            mock.patch.object(
                self.runnerctl,
                "check_prerequisites",
                side_effect=self.runnerctl.RunnerError("not ready"),
            ),
            mock.patch.object(self.runnerctl, "ensure_account") as ensure_account,
            self.assertRaisesRegex(self.runnerctl.RunnerError, "not ready"),
        ):
            self.runnerctl.reconcile(instance, self.platform)

        ensure_account.assert_not_called()

    def test_manager_mounts_socket_but_job_configuration_does_not(self) -> None:
        instance = self.instances["frontend"]
        manager = self.runnerctl.render_service(instance, self.platform)
        job = self.runnerctl.render_registration_template(instance)
        self.assertIn("podman.sock:/run/podman/podman.sock:rw", manager)
        self.assertNotIn("podman.sock:/run/podman/podman.sock:rw", job)
        self.assertIn("--network host", manager)
        self.assertIn(
            "  --dns 100.100.100.100 \\\n  docker.io/gitlab/gitlab-runner:v18.10.1 \\",
            manager,
        )
        self.assertNotIn("\n+", manager)
        self.assertIn('volumes = ["/cache"]', job)

    def test_service_account_rejects_supplementary_host_roles(self) -> None:
        instance = self.instances["frontend"]
        entry = self.runnerctl.pwd.struct_passwd(
            (
                instance["account"]["user"],
                "x",
                instance["account"]["uid"],
                1001,
                "",
                instance["account"]["home"],
                "/bin/bash",
            )
        )
        primary_group = self.runnerctl.grp.struct_group(
            (instance["account"]["user"], "x", 1001, [])
        )
        with (
            mock.patch.object(self.runnerctl.pwd, "getpwnam", return_value=entry),
            mock.patch.object(self.runnerctl.grp, "getgrgid", return_value=primary_group),
            mock.patch.object(self.runnerctl.os, "getgrouplist", return_value=[1001, 998]),
            self.assertRaisesRegex(self.runnerctl.RunnerError, "supplementary"),
        ):
            self.runnerctl.ensure_account(instance, self.platform)

    def test_run_as_clears_the_parent_environment(self) -> None:
        instance = self.instances["frontend"]
        entry = self.runnerctl.pwd.struct_passwd(
            (
                instance["account"]["user"],
                "x",
                instance["account"]["uid"],
                1001,
                "",
                instance["account"]["home"],
                "/bin/bash",
            )
        )
        completed = subprocess.CompletedProcess([], 0)
        # NixOS keeps the setuid newuidmap and newgidmap in /run/wrappers/bin.
        for name, search in (
            ("arch", "/usr/bin"),
            ("nixos", "/run/wrappers/bin:/run/current-system/sw/bin"),
        ):
            with (
                self.subTest(platform=name),
                mock.patch.object(self.runnerctl, "run", return_value=completed) as invoked,
            ):
                self.runnerctl.run_as(
                    entry, [PLATFORMS[name]["podman"], "info"], platform=PLATFORMS[name]
                )
                arguments = invoked.call_args.args[0]
                self.assertIn("--ignore-environment", arguments)
                self.assertIn(f"PATH={search}", arguments)

    def test_root_commands_keep_the_callers_directory(self) -> None:
        # A declared CA path can be relative to the instance file, so curl --cacert
        # must resolve it from the caller's directory.
        completed = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(self.runnerctl.subprocess, "run", return_value=completed) as native:
            self.runnerctl.run(["/fixture/curl"], capture=True)

        self.assertIsNone(native.call_args.kwargs["cwd"])

    def test_atomic_write_preserves_an_unchanged_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "managed"
            path.write_text("desired\n")
            path.chmod(0o600)
            before = path.stat()

            changed = self.runnerctl.atomic_write(
                path,
                "desired\n",
                mode=0o600,
                uid=os.getuid(),
                gid=os.getgid(),
            )

            self.assertFalse(changed)
            self.assertEqual(before.st_ino, path.stat().st_ino)

    def test_ca_trust_refresh_is_retried_after_files_already_match(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config"
            config.mkdir()
            certificate = root / "public.crt"
            certificate.write_text("public certificate fixture\n")
            instance = copy.deepcopy(self.instances["frontend"])
            instance["gitlab"]["caCertificate"] = str(certificate)
            entry = self.runnerctl.pwd.struct_passwd(
                ("fixture", "x", os.getuid(), os.getgid(), "", str(root), "/bin/bash")
            )
            platform = {
                **self.platform,
                "caAnchorDirectory": str(root / "anchors"),
                "containerCertsDirectory": str(root / "registry"),
            }
            write = self.runnerctl.atomic_write

            def write_as_test_user(path, content, **kwargs):
                return write(path, content, **{**kwargs, "uid": os.getuid(), "gid": os.getgid()})

            with (
                mock.patch.object(self.runnerctl.os, "fchown"),
                mock.patch.object(self.runnerctl, "atomic_write", side_effect=write_as_test_user),
                mock.patch.object(
                    self.runnerctl,
                    "run",
                    side_effect=[
                        self.runnerctl.RunnerError("trust failed"),
                        subprocess.CompletedProcess([], 0),
                    ],
                ) as invoked,
            ):
                with self.assertRaisesRegex(self.runnerctl.RunnerError, "trust failed"):
                    self.runnerctl.reconcile_ca(instance, entry, config, platform)

                self.assertTrue((config / ".trust.pending").exists())
                self.runnerctl.reconcile_ca(instance, entry, config, platform)
                self.assertFalse((config / ".trust.pending").exists())
                self.assertEqual(invoked.call_count, 2)

    def test_atomic_write_removes_a_temporary_file_after_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "managed"
            with (
                mock.patch.object(
                    self.runnerctl.os,
                    "replace",
                    side_effect=OSError("simulated replacement failure"),
                ),
                self.assertRaises(OSError),
            ):
                self.runnerctl.atomic_write(
                    path,
                    "sensitive test value\n",
                    mode=0o600,
                    uid=os.getuid(),
                    gid=os.getgid(),
                )

            self.assertEqual(list(root.iterdir()), [])

    def test_registration_passes_only_an_allowlisted_environment(self) -> None:
        instance = self.instances["frontend"]
        authentication_value = "".join(("gl", "rt-", "test-only-value"))
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config_directory = home / "gitlab-runner/config"
            config_directory.mkdir(parents=True)
            entry = self.runnerctl.pwd.struct_passwd(
                (
                    instance["account"]["user"],
                    "x",
                    os.getuid(),
                    os.getgid(),
                    "",
                    str(home),
                    "/bin/bash",
                )
            )
            completed = subprocess.CompletedProcess([], 0)
            rendered = StringIO()
            self.platform = PLATFORMS["nixos"]
            with (
                redirect_stderr(rendered),
                mock.patch.dict(
                    os.environ,
                    {
                        "GITLAB_RUNNER_TOKEN": authentication_value,
                        "UNRELATED_SECRET": "must-not-cross-the-boundary",
                    },
                    clear=True,
                ),
                mock.patch.object(self.runnerctl, "require_root"),
                mock.patch.object(self.runnerctl.pwd, "getpwnam", return_value=entry),
                mock.patch.object(
                    self.runnerctl.subprocess, "run", return_value=completed
                ) as invoked,
                mock.patch.object(self.runnerctl, "reconcile"),
                mock.patch.object(self.runnerctl, "verify"),
            ):
                self.runnerctl.register(instance, self.platform)

            arguments = invoked.call_args.args[0]
            environment = invoked.call_args.kwargs["env"]
            # The caller's directory can deny the Runner account.
            self.assertEqual(invoked.call_args.kwargs["cwd"], "/")
            self.assertNotIn(authentication_value, arguments)
            self.assertEqual(environment["CI_SERVER_TOKEN"], authentication_value)
            self.assertNotIn("UNRELATED_SECRET", environment)
            # The account's commands search the platform path, not the caller's.
            self.assertEqual(environment["PATH"], PLATFORMS["nixos"]["path"])
            self.assertIn("[done] Registering Runner", rendered.getvalue())
            self.assertNotIn(authentication_value, rendered.getvalue())

    def test_manager_inspection_rejects_runtime_drift(self):
        instance = self.instances["frontend"]
        uid = instance["account"]["uid"]
        state = {
            "running": True,
            "network": "host",
            "privileged": False,
            "image": "fixture-image",
            "mounts": [
                {
                    "Type": "bind",
                    "Source": source,
                    "Destination": destination,
                    "RW": True,
                }
                for destination, source in {
                    "/etc/gitlab-runner": instance["account"]["home"] + "/gitlab-runner/config",
                    "/cache": instance["account"]["home"] + "/gitlab-runner/cache",
                    "/run/podman/podman.sock": f"/run/user/{uid}/podman/podman.sock",
                }.items()
            ],
        }
        self.assertTrue(self.runnerctl.manager_matches(instance, uid, state, "fixture-image"))
        for change in (
            {"running": False},
            {"network": "bridge"},
            {"privileged": True},
            {"image": "other"},
            {"mounts": []},
            {"mounts": state["mounts"] + [state["mounts"][0]]},
        ):
            self.assertFalse(
                self.runnerctl.manager_matches(instance, uid, state | change, "fixture-image")
            )

        state["mounts"][2]["Source"] = "/run/user/999/podman/podman.sock"
        self.assertFalse(self.runnerctl.manager_matches(instance, uid, state, "fixture-image"))
        self.assertFalse(self.runnerctl.manager_matches(instance, uid, [], "fixture-image"))

    def test_existing_account_requires_locked_password(self):
        instance = self.instances["frontend"]
        account = instance["account"]
        entry = self.runnerctl.pwd.struct_passwd(
            (
                account["user"],
                "x",
                account["uid"],
                1001,
                "",
                account["home"],
                "/bin/bash",
            )
        )
        primary = self.runnerctl.grp.struct_group((account["user"], "x", 1001, []))
        for state in ("L", "P", "NP"):
            with (
                mock.patch.object(self.runnerctl.pwd, "getpwnam", return_value=entry),
                mock.patch.object(self.runnerctl.grp, "getgrgid", return_value=primary),
                mock.patch.object(self.runnerctl.os, "getgrouplist", return_value=[1001]),
                mock.patch.object(
                    self.runnerctl,
                    "run",
                    return_value=subprocess.CompletedProcess(
                        [], 0, f"{account['user']} {state} fixture"
                    ),
                ),
            ):
                if state == "L":
                    self.assertEqual(
                        self.runnerctl.ensure_account(instance, self.platform),
                        entry,
                    )
                else:
                    with self.assertRaisesRegex(self.runnerctl.RunnerError, "locked password"):
                        self.runnerctl.ensure_account(instance, self.platform)

    def test_job_network_retries_with_ipv4_only_when_the_name_does_not_resolve(self) -> None:
        instance = self.instances["frontend"]
        entry = self.runnerctl.pwd.struct_passwd(
            (
                instance["account"]["user"],
                "x",
                os.getuid(),
                os.getgid(),
                "",
                instance["account"]["home"],
                "/bin/bash",
            )
        )
        completed = subprocess.CompletedProcess([], 0, "", "")
        unresolved = subprocess.CompletedProcess([], 6, "", "")
        refused = subprocess.CompletedProcess([], 7, "", "")
        retry_failure = self.runnerctl.RunnerError("retry failed")
        cases = (
            ("retry passes", [unresolved, completed], None),
            ("retry fails", [unresolved, retry_failure], "retry failed"),
            ("other failure", [refused], "exit code 7"),
        )
        for name, curl_results, error in cases:
            rendered = StringIO()
            with (
                self.subTest(name),
                redirect_stderr(rendered),
                mock.patch.object(
                    self.runnerctl,
                    "run_as",
                    side_effect=[completed, *curl_results, completed],
                ) as invoked,
            ):
                if error is None:
                    self.runnerctl.validate_job_network(instance, self.platform, entry)
                else:
                    with self.assertRaisesRegex(self.runnerctl.RunnerError, error):
                        self.runnerctl.validate_job_network(instance, self.platform, entry)

                calls = [call.args[1] for call in invoked.call_args_list]
                self.assertEqual(len(calls), len(curl_results) + 2)
                # A job ignores the host's /etc/hosts; the CA file has mode 0600.
                options = calls[1][: calls[1].index(instance["validation"]["image"])]
                self.assertIn("--no-hosts", options)
                self.assertEqual(options[options.index("--user") + 1], "0")
                # Public job checks keep curl's output in failure diagnostics.
                for call in invoked.call_args_list[1:-1]:
                    self.assertTrue(call.kwargs["public"])

                if len(curl_results) == 2:
                    self.assertEqual(calls[2], [*calls[1], "--ipv4"])

                passed_over_ipv4 = "passed over IPv4 only" in rendered.getvalue()
                self.assertEqual(passed_over_ipv4, name == "retry passes")
                self.assertEqual(calls[-1][1:4], ["network", "rm", "--force"])


class Crash(BaseException):
    """The end of the process; no error handler runs for it."""


class ReconcileTests(unittest.TestCase):
    """Reconcile against a fake host: idempotence, retry and drift handling."""

    STAGES = (
        "Checking prerequisites",
        "Preparing account, sub-IDs and runtime",
        "Reconciling trust and configuration",
        "Preparing manager image",
        "Converging Runner service",
    )

    def setUp(self) -> None:
        self.instance = copy.deepcopy(load_instances(INSTANCE_FILES)["frontend"])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.entry = operations.pwd.struct_passwd(
            (
                self.instance["account"]["user"],
                "x",
                os.getuid(),
                os.getgid(),
                "",
                str(self.root),
                "/bin/bash",
            )
        )
        self.paths = operations.HostPaths(
            self.root / "subuid", self.root / "subgid", self.root / "run"
        )
        bus = self.paths.runtime / str(self.entry.pw_uid) / "bus"
        bus.parent.mkdir(parents=True)
        bus.touch()
        self.platform = {
            **PLATFORMS["arch"],
            "caAnchorDirectory": str(self.root / "anchors"),
            "containerCertsDirectory": str(self.root / "certs"),
        }
        self.calls: list[list[str]] = []
        self.active = False
        self.image_present = False
        self.fail_restart = False
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ("require_root", "check_prerequisites", "verify_rootless_podman"):
            stack.enter_context(mock.patch.object(operations, name))

        stack.enter_context(mock.patch.object(operations, "inspect_policy", return_value=[]))
        stack.enter_context(
            mock.patch.object(operations, "ensure_account", return_value=self.entry)
        )
        stack.enter_context(
            mock.patch.object(operations, "ensure_subordinate_range", side_effect=self.allocate)
        )
        self.native_run = stack.enter_context(
            mock.patch.object(operations, "run", return_value=subprocess.CompletedProcess([], 0))
        )
        stack.enter_context(mock.patch.object(operations, "run_as", side_effect=self.run_as))
        self.inspect = stack.enter_context(
            mock.patch.object(operations, "inspect_manager", return_value="matches-declaration")
        )

    def allocate(
        self, path: Path, user: str, desired: dict[str, int], *, aliases: tuple[str, ...] = ()
    ) -> None:
        self.assertTrue(path.is_relative_to(self.root))
        ensure_subordinate_range(
            path, user, desired, uid=os.getuid(), gid=os.getgid(), aliases=aliases
        )

    def run_as(self, _entry, command, **_kwargs):
        self.calls.append(command)
        if command[1:3] == ["image", "exists"]:
            return subprocess.CompletedProcess(command, 0 if self.image_present else 1)

        if command[1:2] == ["pull"]:
            self.image_present = True

        if "is-active" in command:
            return subprocess.CompletedProcess(command, 0 if self.active else 3)

        if "restart" in command and self.fail_restart:
            raise operations.RunnerError("restart failed")

        if "start" in command or "restart" in command:
            self.active = True

        return subprocess.CompletedProcess(command, 0)

    def reconcile(self) -> bool:
        return operations.reconcile(self.instance, self.platform, paths=self.paths)

    @property
    def pending(self) -> Path:
        return self.root / "gitlab-runner/config/.reconcile.pending"

    def restarted(self) -> bool:
        return any("restart" in call for call in self.calls)

    def change_memory(self) -> None:
        self.instance["runner"]["memory"] = "8g"
        artifacts = self.instance["artifacts"]
        artifacts["registrationTemplate"] = artifacts["registrationTemplate"].replace(
            'memory = "4g"', 'memory = "8g"'
        )

    def test_numeric_alias_conflict_stops_reconcile_before_native_changes(self) -> None:
        allocations = (
            (self.paths.subuid, self.instance["account"]["subUid"]),
            (self.paths.subgid, self.instance["account"]["subGid"]),
        )
        for target, _ in allocations:
            with self.subTest(target=target):
                for path, allocation in allocations:
                    path.write_text(
                        f"{self.entry.pw_name}:{allocation['start']}:{allocation['count']}\n"
                    )

                target.write_text(target.read_text() + f"{self.entry.pw_uid}:300000:65536\n")
                before = {path: path.read_bytes() for path, _ in allocations}
                self.calls.clear()
                self.native_run.reset_mock()
                with redirect_stderr(StringIO()), self.assertRaises(operations.RunnerError):
                    self.reconcile()

                self.assertEqual({path: path.read_bytes() for path, _ in allocations}, before)
                self.native_run.assert_not_called()
                self.assertEqual(self.calls, [])
                self.assertFalse(self.pending.exists())

    def nixos(self, *, linger: bool, shift: int = 0) -> HostPaths:
        self.platform |= {
            key: value
            for key, value in PLATFORMS["nixos"].items()
            if key not in ("caAnchorDirectory", "containerCertsDirectory")
        }
        paths = HostPaths(
            self.paths.subuid, self.paths.subgid, self.paths.runtime, linger=self.root / "linger"
        )
        if linger:
            (paths.linger / self.entry.pw_name).parent.mkdir()
            (paths.linger / self.entry.pw_name).touch()

        account = self.instance["account"]
        for path, key in ((paths.subuid, "subUid"), (paths.subgid, "subGid")):
            path.write_text(f"{self.entry.pw_name}:{account[key]['start'] + shift}:65536\n")

        self.native_run.side_effect = lambda argv, **_: subprocess.CompletedProcess(
            argv, 0, f"{self.entry.pw_name} L 1970-01-02 -1 -1 -1 -1\n", ""
        )

        return paths

    def test_nixos_reconcile_leaves_the_account_and_sub_ids_to_the_host(self) -> None:
        paths = self.nixos(linger=True)
        before = {path: path.read_bytes() for path in (paths.subuid, paths.subgid)}
        with (
            mock.patch.object(operations.inspection, "inspect_account", return_value=self.entry),
            redirect_stderr(StringIO()),
        ):
            self.assertTrue(operations.reconcile(self.instance, self.platform, paths=paths))

        self.assertEqual({path: path.read_bytes() for path in before}, before)
        native = [argv for call in self.native_run.call_args_list for argv in [call.args[0]]]
        self.assertFalse(any(Path(argv[0]).name in {"useradd", "usermod"} for argv in native))
        self.assertNotIn("enable-linger", [word for argv in native for word in argv])
        self.assertTrue(self.active)

    def test_nixos_reconcile_stops_before_the_marker_without_the_host_account(self) -> None:
        for account, linger, shift in (
            (None, True, 0),
            (self.entry, False, 0),
            (self.entry, True, 65536),
        ):
            with self.subTest(account=account, linger=linger, shift=shift):
                paths = self.nixos(linger=linger, shift=shift)
                self.calls.clear()
                with (
                    mock.patch.object(
                        operations.inspection, "inspect_account", return_value=account
                    ),
                    redirect_stderr(StringIO()),
                    self.assertRaisesRegex(
                        operations.RunnerError, "services.gitlab-runnerctl.instances"
                    ),
                ):
                    operations.reconcile(self.instance, self.platform, paths=paths)

                self.assertEqual(self.calls, [])
                self.assertFalse(self.pending.exists())
                shutil.rmtree(paths.linger, ignore_errors=True)

    def test_first_reconcile_reports_every_stage(self) -> None:
        rendered = StringIO()
        with redirect_stderr(rendered):
            self.assertTrue(self.reconcile())

        for stage in self.STAGES:
            self.assertIn(stage, rendered.getvalue())

    def test_second_reconcile_changes_nothing(self) -> None:
        with redirect_stderr(StringIO()):
            self.reconcile()

        files = [path for path in self.root.rglob("*") if path.is_file()]
        before = {path: path.stat().st_ino for path in files}
        self.calls.clear()
        with redirect_stderr(StringIO()):
            self.assertFalse(self.reconcile())

        self.assertEqual(before, {path: path.stat().st_ino for path in files})
        mutating = ("restart", "pull", "daemon-reload")
        self.assertFalse(any(word in call for call in self.calls for word in mutating))

    def test_failed_restart_keeps_pending_and_the_next_run_retries(self) -> None:
        with redirect_stderr(StringIO()):
            self.reconcile()

        self.change_memory()
        self.fail_restart = True
        failure = StringIO()
        with (
            redirect_stderr(failure),
            self.assertRaisesRegex(operations.RunnerError, "restart failed"),
        ):
            self.reconcile()

        self.assertIn("[failed] Converging Runner service", failure.getvalue())
        self.assertNotIn("[done] Converging Runner service", failure.getvalue())
        self.assertTrue(self.pending.exists())
        self.fail_restart = False
        with redirect_stderr(StringIO()):
            self.assertTrue(self.reconcile())
            self.assertFalse(self.pending.exists())
            self.assertFalse(self.reconcile())

    def test_manager_drift_forces_a_restart_until_it_succeeds(self) -> None:
        with redirect_stderr(StringIO()):
            self.reconcile()

        self.inspect.return_value = "drifted"
        self.fail_restart = True
        with (
            redirect_stderr(StringIO()),
            self.assertRaisesRegex(operations.RunnerError, "restart failed"),
        ):
            self.reconcile()

        self.assertTrue(self.pending.exists())
        self.fail_restart = False
        self.calls.clear()
        with redirect_stderr(StringIO()):
            self.assertTrue(self.reconcile())

        self.assertTrue(self.restarted())
        self.inspect.return_value = "matches-declaration"
        with redirect_stderr(StringIO()):
            self.assertFalse(self.reconcile())

    def with_ca(self) -> Path:
        """Declare a CA; system paths look root-owned. Return the registry directory."""
        certificate = self.root / "public.crt"
        certificate.write_text("public certificate fixture\n")
        self.instance["gitlab"]["caCertificate"] = str(certificate)
        system = (
            Path(self.platform["caAnchorDirectory"]),
            Path(self.platform["containerCertsDirectory"]),
        )
        write = operations.atomic_write
        info = inspection.path_info

        def write_as_test_user(path, content, **kwargs):
            return write(path, content, **{**kwargs, "uid": os.getuid(), "gid": os.getgid()})

        def root_info(path):
            result = info(path)
            if (
                result is not None
                and path not in self.not_root
                and any(parent in path.parents for parent in system)
            ):
                fields = list(result)
                fields[4:6] = [0, 0]

                return os.stat_result(fields)

            return result

        self.not_root: set[Path] = set()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(operations.os, "fchown"))
        stack.enter_context(
            mock.patch.object(operations, "atomic_write", side_effect=write_as_test_user)
        )
        stack.enter_context(mock.patch.object(inspection, "path_info", side_effect=root_info))

        return system[1] / gitlab_hostname(self.instance)

    def drop_ca(self) -> None:
        del self.instance["gitlab"]["caCertificate"]

    def quiet(self) -> bool:
        with redirect_stderr(StringIO()):
            return self.reconcile()

    def failing(self, message: str) -> None:
        with redirect_stderr(StringIO()), self.assertRaisesRegex(operations.RunnerError, message):
            self.reconcile()

    def copy_name(self) -> str:
        return f"runnerctl-{self.instance['runner']['serviceName']}.crt"

    def staging(self, directory: Path, *names: str) -> Path:
        """A leftover staging directory of `directory` with its record and `names`."""
        staging = operations.registry_staging(directory)
        staging.mkdir(parents=True)
        operations.registry_record(staging).write_text("fixture record\n")
        for name in names:
            (staging / name).write_text("fixture content\n")

        return staging

    def move_host(self, host: str = "new.gitlab.example") -> Path:
        """Declare another GitLab host. Return its registry directory."""
        gitlab = self.instance["gitlab"]
        old = gitlab_hostname(self.instance)
        for key in ("url", "healthUrl"):
            gitlab[key] = gitlab[key].replace(old, host)

        return Path(self.platform["containerCertsDirectory"]) / host

    def copies(self, directory: Path) -> tuple[Path, Path]:
        """The manager copy and the registry copy of the GitLab host of `directory`."""
        certs = self.root / "gitlab-runner/config/certs"

        return certs / f"{directory.name}.crt", directory / self.copy_name()

    def reported(self) -> str:
        """Reconcile, and return what it prints to stdout."""
        output = StringIO()
        with redirect_stdout(output):
            self.quiet()

        return output.getvalue()

    def test_changed_host_removes_the_copies_of_the_old_host(self) -> None:
        for dropped in (False, True):
            with self.subTest(dropped=dropped):
                old = self.with_ca()
                self.quiet()
                new = self.move_host(f"{'dropped' if dropped else 'new'}.example")
                if dropped:
                    self.drop_ca()

                self.assertTrue(self.quiet())
                for path in (*self.copies(old), old):
                    self.assertFalse(path.exists(), path)

                for path in (*self.copies(new), operations.registry_record(new)):
                    self.assertEqual(path.exists(), not dropped, path)

                self.assertFalse(self.quiet())

    def test_changed_host_keeps_and_names_a_directory_with_another_entry(self) -> None:
        old = self.with_ca()
        self.quiet()
        # A second instance uses the same GitLab host.
        other = old / "runnerctl-other.crt"
        other.write_text("other fixture certificate\n")
        self.move_host()
        self.assertIn(f"keep registry certificate directory {old}:", self.reported())
        self.assertFalse(any(path.exists() for path in self.copies(old)))
        self.assertEqual(sorted(old.iterdir()), sorted([operations.registry_record(old), other]))
        self.assertEqual(self.reported(), "")

    def test_changed_host_keeps_an_empty_directory_without_a_record(self) -> None:
        old = self.with_ca()
        old.mkdir(parents=True)
        self.quiet()
        self.move_host()
        self.assertIn(f"keep registry certificate directory {old}:", self.reported())
        self.assertEqual(list(old.iterdir()), [])

    def test_manager_certificate_without_its_registry_copy_stays(self) -> None:
        declared = self.with_ca()
        self.quiet()
        operator = self.copies(declared.with_name("operator.example"))[0]
        operator.write_text("operator fixture certificate\n")
        self.quiet()
        self.move_host()
        self.quiet()
        self.drop_ca()
        self.quiet()
        self.assertEqual(operator.read_text(), "operator fixture certificate\n")

    def test_operator_manager_certificate_of_the_declared_host_stays_without_a_ca(self) -> None:
        # GitLab Runner reads this path by itself, so an operator can use it without a declared CA.
        declared = self.with_ca()
        self.drop_ca()
        operator = self.copies(declared)[0]
        self.quiet()
        operator.parent.mkdir(mode=0o700)
        operator.write_text("operator fixture certificate\n")
        self.assertFalse(self.quiet())
        self.assertEqual(operator.read_text(), "operator fixture certificate\n")

    def test_changed_host_keeps_a_copy_that_an_operator_replaced(self) -> None:
        old = self.with_ca()
        self.quiet()
        manager, registry = self.copies(old)
        original = registry.read_text()
        self.move_host()

        def replace(path):
            path.unlink()
            path.write_bytes(b"\xff operator fixture certificate\n")

        def link(path):
            path.unlink()
            path.symlink_to(self.root / "public.crt")

        def hard_link(path):
            path.with_suffix(".bak").hardlink_to(path)

        def disown(path):
            self.not_root.add(path)

        cases = (
            (manager, replace),
            (registry, replace),
            (manager, link),
            (registry, link),
            (manager, hard_link),
            (registry, hard_link),
            (registry, disown),
        )
        for path, change in cases:
            with self.subTest(path=path, change=change.__name__):
                for copy_path in (manager, registry):
                    copy_path.unlink(missing_ok=True)
                    copy_path.write_text(original)

                self.not_root.clear()
                change(path)
                before = {p: (p.lstat().st_ino, p.read_bytes()) for p in (manager, registry)}
                output = self.reported()
                self.assertIn(f"keep CA copies {manager} and {registry}:", output)
                self.assertEqual(
                    {p: (p.lstat().st_ino, p.read_bytes()) for p in (manager, registry)}, before
                )
                self.assertTrue(operations.registry_record(old).is_file())
                path.with_suffix(".bak").unlink(missing_ok=True)

    def test_changed_host_does_not_follow_a_linked_registry_directory(self) -> None:
        old = self.with_ca()
        self.quiet()
        alias = old.with_name("alias.example")
        alias.symlink_to(old, target_is_directory=True)
        manager = self.copies(alias)[0]
        manager.write_text(self.copies(old)[0].read_text())
        self.quiet()
        self.assertTrue(alias.is_symlink())
        self.assertTrue(manager.is_file())
        self.assertTrue(all(path.is_file() for path in self.copies(old)))

    def crash(self, name: str, target: str, *, after: bool = False):
        """Patch `os.<name>` to end the process at the call for `target`."""
        call = getattr(os, name)

        def stop(path, *args, **kwargs):
            if path != target:
                return call(path, *args, **kwargs)

            if after:
                call(path, *args, **kwargs)

            raise Crash

        return mock.patch.object(os, name, side_effect=stop)

    def test_interrupted_withdrawal_of_an_old_host_is_finished_by_the_next_reconcile(self) -> None:
        for number, stop in enumerate(
            (
                "manager",
                "manager gone",
                "registry",
                "registry gone",
                "record",
                "record gone",
                "rmdir",
            )
        ):
            with self.subTest(stop=stop):
                old = self.with_ca()
                self.quiet()
                manager, registry = self.copies(old)
                record, staging = operations.registry_record(old), operations.registry_staging(old)
                target = {"manager": manager, "registry": registry, "record": record}.get(
                    stop.split()[0], staging
                )
                self.move_host(f"next{number}.example")
                call = "rmdir" if stop == "rmdir" else "unlink"
                with (
                    self.crash(call, target.name, after=stop.endswith("gone")),
                    redirect_stderr(StringIO()),
                    self.assertRaises(Crash),
                ):
                    self.reconcile()

                self.assertTrue(self.pending.exists())
                self.assertTrue(old.exists() or staging.exists())
                self.assertTrue(self.quiet())
                self.assertFalse(any(p.exists() for p in (manager, registry, old, staging)))
                self.assertFalse(self.pending.exists())

    def test_interrupted_install_leaves_nothing_after_a_host_change(self) -> None:
        names = ("record", "registry", "manager", "system")
        for number, stop in enumerate((*names, "rename")):
            for after in (False, True) if stop != "rename" else (False,):
                with self.subTest(stop=stop, after=after):
                    old = self.with_ca()
                    old = self.move_host(f"first{number}{after:d}.example")
                    manager, registry = self.copies(old)
                    staging = operations.registry_staging(old)
                    target = {
                        "record": operations.registry_record(staging),
                        "registry": registry,
                        "manager": manager,
                        "system": Path(self.platform["caAnchorDirectory"]) / self.copy_name(),
                    }.get(stop)
                    target_write = operations.atomic_write

                    def stopped(path, *args, target=target, after=after, call=target_write, **kw):
                        if path != target:
                            return call(path, *args, **kw)

                        if after:
                            call(path, *args, **kw)

                        raise Crash

                    def no_rename(*_args):
                        raise Crash

                    patch = (
                        self.libc(no_rename)
                        if stop == "rename"
                        else mock.patch.object(operations, "atomic_write", side_effect=stopped)
                    )
                    with patch, redirect_stderr(StringIO()), self.assertRaises(Crash):
                        self.reconcile()

                    self.move_host(f"second{number}{after:d}.example")
                    self.assertTrue(self.quiet())
                    self.assertFalse(any(p.exists() for p in (manager, registry, old, staging)))
                    self.assertFalse(self.quiet())

    def test_leftover_directory_of_another_host_goes_without_a_restart(self) -> None:
        declared = self.with_ca()
        self.quiet()
        for staged in (False, True):
            with self.subTest(staged=staged):
                other = declared.with_name("other.example")
                leftover = operations.registry_staging(other) if staged else other
                leftover.mkdir()
                operations.registry_record(leftover).write_text("fixture record\n")
                self.calls.clear()
                self.assertTrue(self.quiet())
                self.assertFalse(leftover.exists())
                self.assertFalse(self.restarted())
                self.assertFalse(self.quiet())

    def test_foreign_staging_directory_of_another_host_stays(self) -> None:
        declared = self.with_ca()
        self.quiet()
        staging = self.staging(declared.with_name("other.example"), "operator.conf")
        self.assertFalse(self.quiet())
        self.assertTrue((staging / "operator.conf").is_file())

    def test_foreign_staging_directory_keeps_the_directory_of_an_old_host(self) -> None:
        old = self.with_ca()
        self.quiet()
        staging = self.staging(old, "operator.conf")
        self.move_host()
        keep = (
            f"keep registry certificate directory {old}:"
            f" staging directory {staging} blocks its removal\n"
        )
        self.assertEqual(self.reported(), keep)
        self.assertFalse(any(path.exists() for path in self.copies(old)))
        # The report stays until the operator acts, and it is no change.
        self.assertEqual(self.reported(), keep)
        with redirect_stdout(StringIO()):
            self.assertFalse(self.quiet())

        self.assertEqual(list(old.iterdir()), [operations.registry_record(old)])
        self.assertTrue((staging / "operator.conf").is_file())
        (staging / "operator.conf").unlink()
        self.assertTrue(self.quiet())
        self.assertFalse(old.exists() or staging.exists())

    def test_existing_registry_directory_keeps_its_mode(self) -> None:
        # Its metadata can change after the static inspection refused other values.
        directory = self.with_ca()
        directory.mkdir(parents=True)
        directory.chmod(0o711)
        self.quiet()
        self.assertEqual(directory.stat().st_mode & 0o777, 0o711)

    def test_dropped_ca_removes_the_registry_directory(self) -> None:
        directory = self.with_ca()
        self.quiet()
        self.assertTrue(operations.registry_record(directory).is_file())
        self.drop_ca()
        self.assertTrue(self.quiet())
        self.assertFalse(directory.exists())
        self.assertFalse(self.quiet())
        # A directory left with only its record is a change on its own.
        directory.mkdir()
        operations.registry_record(directory).write_text("fixture record\n")
        self.assertTrue(self.quiet())
        self.assertFalse(directory.exists())

    def libc(self, renameat2=None):
        """Patch the C library that the rename loads; without `renameat2`, it lacks the call."""
        stub = SimpleNamespace() if renameat2 is None else SimpleNamespace(renameat2=renameat2)

        return mock.patch.object(ctypes, "CDLL", return_value=stub)

    def test_interrupted_registry_directory_is_finished_by_the_next_reconcile(self) -> None:
        directory = self.with_ca()
        staging = operations.registry_staging(directory)

        def fail(*_args):
            ctypes.set_errno(errno.EIO)
            return -1

        with self.libc(fail):
            self.failing("cannot create registry certificate directory")

        self.assertFalse(directory.exists())
        self.assertEqual(
            [path.name for path in staging.iterdir()],
            [operations.registry_record(staging).name],
        )
        self.assertTrue(self.pending.exists())
        self.quiet()
        self.assertEqual(
            sorted(path.name for path in directory.iterdir()),
            sorted([operations.registry_record(directory).name, self.copy_name()]),
        )
        self.assertFalse(staging.exists())
        self.assertFalse(self.pending.exists())

    def test_reconcile_finishes_an_empty_staging_directory(self) -> None:
        directory = self.with_ca()
        staging = operations.registry_staging(directory)
        staging.mkdir(parents=True)
        self.quiet()
        self.assertTrue(operations.registry_record(directory).is_file())
        self.assertFalse(staging.exists())

    def test_creation_refuses_a_staging_temporary_name_that_is_not_a_root_file(self) -> None:
        directory = self.with_ca()
        name = ".nix-adapter-" + "0" * 32
        for kind in ("foreign file", "directory"):
            with self.subTest(kind=kind):
                staging = operations.registry_staging(directory)
                shutil.rmtree(staging, ignore_errors=True)
                staging.mkdir(parents=True)
                if kind == "directory":
                    (staging / name).mkdir()
                else:
                    (staging / name).write_text("foreign fixture content\n")
                    self.not_root.add(staging / name)

                self.failing("unexpected registry certificate staging directory")
                self.assertTrue((staging / name).exists())
                self.assertFalse(directory.exists())

    def test_dropped_ca_keeps_a_registry_directory_with_an_operator_file(self) -> None:
        directory = self.with_ca()
        self.quiet()
        kept = directory / "operator.conf"
        kept.write_text("kept fixture content\n")
        self.drop_ca()
        self.assertIn(f"keep registry certificate directory {directory}:", self.reported())
        self.assertEqual(
            sorted(directory.iterdir()), sorted([operations.registry_record(directory), kept])
        )
        self.assertEqual(kept.read_text(), "kept fixture content\n")

    def test_reconcile_cleans_adapter_temporary_files_in_its_staging(self) -> None:
        directory = self.with_ca()
        staging = self.staging(directory, ".nix-adapter-" + "0" * 32)
        self.quiet()
        self.assertEqual(
            sorted(path.name for path in directory.iterdir()),
            sorted([operations.registry_record(directory).name, self.copy_name()]),
        )
        self.assertFalse(staging.exists())

    def test_creation_refuses_a_directory_that_appears_before_the_rename(self) -> None:
        directory = self.with_ca()

        def operator_mkdir(*args):
            directory.mkdir()
            return REAL_LIBC.renameat2(*args)

        with self.libc(operator_mkdir):
            self.failing("registry certificate directory appeared")

        self.assertEqual(list(directory.iterdir()), [])

    def test_creation_refuses_without_renameat2(self) -> None:
        directory = self.with_ca()
        message = f"without renameat2 and RENAME_NOREPLACE: {directory}"
        with self.libc():
            self.failing(message)

        for code in (errno.ENOSYS, errno.EINVAL):
            with self.subTest(errno=errno.errorcode[code]):

                def unsupported(*_args, code=code):
                    ctypes.set_errno(code)
                    return -1

                with self.libc(unsupported):
                    self.failing(message)

        self.assertFalse(directory.exists())

    def test_creation_refuses_a_staging_record_that_is_not_a_file(self) -> None:
        directory = self.with_ca()
        for kind in ("symlink", "directory"):
            with self.subTest(kind=kind):
                staging = operations.registry_staging(directory)
                shutil.rmtree(staging, ignore_errors=True)
                staging.mkdir(parents=True)
                record = operations.registry_record(staging)
                if kind == "symlink":
                    record.symlink_to(self.root / "public.crt")
                else:
                    record.mkdir()

                self.failing("unexpected registry certificate staging directory")
                self.assertFalse(directory.exists())

    def test_creation_refuses_a_staging_directory_with_other_content(self) -> None:
        directory = self.with_ca()
        staging = self.staging(directory, "operator.conf")
        self.failing("unexpected registry certificate staging directory")
        self.assertTrue((staging / "operator.conf").is_file())
        self.assertFalse(directory.exists())

    def test_pending_marker_precedes_the_registry_directory_withdrawal(self) -> None:
        directory = self.with_ca()
        self.quiet()
        config = self.root / "gitlab-runner/config"
        for path in (
            config / "certs" / f"{gitlab_hostname(self.instance)}.crt",
            Path(self.platform["caAnchorDirectory"]) / self.copy_name(),
            directory / self.copy_name(),
        ):
            path.unlink()

        self.drop_ca()
        rmdir = os.rmdir

        def refuse(path, *args, **kwargs):
            if path == operations.registry_staging(directory).name:
                raise OSError(errno.EBUSY, "synthetic rmdir failure")

            return rmdir(path, *args, **kwargs)

        with mock.patch.object(os, "rmdir", side_effect=refuse):
            self.failing("cannot remove registry certificate directory")

        self.assertTrue(self.pending.exists())
        self.assertEqual(
            [path.name for path in directory.iterdir()],
            [operations.registry_record(directory).name],
        )
        self.assertTrue(self.quiet())
        self.assertFalse(directory.exists())
        self.assertFalse(self.pending.exists())


class RunnerStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.instance = load_instances(INSTANCE_FILES)["frontend"]
        account = self.instance["account"]
        self.entry = operations.pwd.struct_passwd(
            (account["user"], "x", account["uid"], account["uid"], "", str(self.root), "/bin/bash")
        )
        self.paths = operations.HostPaths(
            self.root / "subuid", self.root / "subgid", self.root / "runtime"
        )
        for path, allocation in (
            (self.paths.subuid, account["subUid"]),
            (self.paths.subgid, account["subGid"]),
        ):
            path.write_text(f"{account['user']}:{allocation['start']}:{allocation['count']}\n")

        self.socket_path = self.paths.runtime / str(self.entry.pw_uid) / "podman/podman.sock"
        self.socket_path.parent.mkdir(parents=True)
        podman_socket = socket.socket(socket.AF_UNIX)
        self.addCleanup(podman_socket.close)
        podman_socket.bind(str(self.socket_path))
        self.registration = self.root / "gitlab-runner/config/config.toml"
        self.registration.parent.mkdir(parents=True)
        self.secret = "fixture-only-registration-value"
        self.registration.write_text(f'[[runners]]\ntoken = "{self.secret}"\n')
        self.service_state = "active"
        self.container_missing = False
        self.manager_state = {
            "running": True,
            "network": "host",
            "privileged": False,
            "image": "fixture-image",
            "mounts": [
                {"Type": "bind", "Source": source, "Destination": target, "RW": True}
                for target, source in {
                    "/etc/gitlab-runner": account["home"] + "/gitlab-runner/config",
                    "/cache": account["home"] + "/gitlab-runner/cache",
                    "/run/podman/podman.sock": f"/run/user/{self.entry.pw_uid}/podman/podman.sock",
                }.items()
            ],
        }
        self.native_calls = []
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(operations.os, "geteuid", return_value=0))
        self.account_lookup = stack.enter_context(
            mock.patch.object(operations.pwd, "getpwnam", return_value=self.entry)
        )
        stack.enter_context(mock.patch.object(operations, "DEFAULT_PATHS", self.paths))
        stack.enter_context(
            mock.patch.object(operations.subprocess, "run", side_effect=self.native)
        )
        for name in ("reconcile", "register", "verify", "operation_lock"):
            stack.enter_context(
                mock.patch.object(operations, name, side_effect=AssertionError("mutation"))
            )

        read_text = Path.read_text

        def fixture_read(path, *args, **kwargs):
            if not (path.is_relative_to(self.root) or path.is_relative_to(FIXTURES)):
                raise AssertionError("status read outside isolated fixtures")

            return read_text(path, *args, **kwargs)

        stack.enter_context(
            mock.patch.object(Path, "read_text", autospec=True, side_effect=fixture_read)
        )

    def native(self, argv, **kwargs):
        self.native_calls.append(argv)
        platform = PLATFORMS["arch"]
        # Account commands run from `/`: the caller's directory can deny the account.
        self.assertEqual(kwargs.get("cwd"), "/")
        if platform["systemctl"] in argv:
            self.assertIn("is-active", argv)
            environment = kwargs["env"]
            self.assertEqual(environment["XDG_RUNTIME_DIR"], str(self.socket_path.parents[1]))
            code = 0 if self.service_state == "active" else 3

            return subprocess.CompletedProcess(argv, code, self.service_state + "\n")

        if platform["podman"] in argv:
            command = argv[argv.index(platform["podman"]) + 1 :]
            if command[0] == "inspect":
                return subprocess.CompletedProcess(
                    argv, int(self.container_missing), json.dumps(self.manager_state)
                )

            if command[:2] == ["image", "inspect"]:
                return subprocess.CompletedProcess(argv, 0, "fixture-image\n")

        raise AssertionError("unexpected native command")

    def inspect(self):
        stdout, stderr = StringIO(), StringIO()
        arguments = [
            "runnerctl",
            "--platform",
            "arch",
            "-c",
            str(INSTANCE_FILES[0]),
            "status",
            "frontend",
        ]
        with (
            mock.patch.object(sys, "argv", arguments),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as exited,
        ):
            cli.main_cli()

        self.assertEqual(exited.exception.code, 0, stderr.getvalue())
        self.assertNotIn(self.secret, stdout.getvalue() + stderr.getvalue())
        line = stdout.getvalue().strip()
        name, fields = line.split(": ", 1)
        self.assertEqual(name, "frontend")

        return dict(field.split("=", 1) for field in fields.split(", "))

    def test_status_native_failure_retains_both_diagnostic_streams(self) -> None:
        original = self.native

        def native(argv, **kwargs):
            if PLATFORMS["arch"]["systemctl"] in argv:
                return subprocess.CompletedProcess(argv, 2, "unavailable", "public status failure")

            return original(argv, **kwargs)

        output = StringIO()
        arguments = [
            "runnerctl",
            "--platform",
            "arch",
            "-c",
            str(INSTANCE_FILES[0]),
            "status",
            "frontend",
        ]
        with (
            mock.patch.object(operations.subprocess, "run", side_effect=native),
            redirect_stderr(output),
            mock.patch.object(sys, "argv", arguments),
            redirect_stdout(StringIO()),
            self.assertRaises(SystemExit) as exited,
        ):
            cli.main_cli()

        self.assertEqual(exited.exception.code, 0)
        self.assertIn("unavailable", output.getvalue())
        self.assertIn("public status failure", output.getvalue())

    def test_status_timeout_retains_partial_streams_and_fails(self) -> None:
        failure = subprocess.TimeoutExpired(
            ["fake", "private-argument"],
            30,
            output=b"partial status glrt-fixture",
            stderr=b"partial status error",
        )
        stdout, stderr = StringIO(), StringIO()
        arguments = [
            "runnerctl",
            "--platform",
            "arch",
            "-c",
            str(INSTANCE_FILES[0]),
            "status",
            "frontend",
        ]
        with (
            mock.patch.object(operations.subprocess, "run", side_effect=failure),
            mock.patch.object(sys, "argv", arguments),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as exited,
        ):
            cli.main_cli()

        self.assertEqual(exited.exception.code, 1)
        self.assertIn("partial status <redacted>", stderr.getvalue())
        self.assertIn("partial status error", stderr.getvalue())
        self.assertNotIn("private-argument", stdout.getvalue() + stderr.getvalue())

    def test_cli_reports_healthy_isolated_state(self) -> None:
        self.assertEqual(
            self.inspect(),
            {
                "account": "present",
                "subids": "ok",
                "socket": "present",
                "service": "active",
                "container": "matches-declaration",
                "registration": "present",
            },
        )

    def test_missing_account_skips_all_native_probes(self) -> None:
        self.account_lookup.side_effect = KeyError("fixture-account")
        self.assertEqual(
            self.inspect(),
            {
                "account": "missing",
                "subids": "missing",
                "socket": "missing",
                "service": "unavailable",
                "container": "absent",
                "registration": "absent",
            },
        )
        self.assertEqual(self.native_calls, [])

    def test_cli_reports_drift_in_either_subordinate_allocation(self) -> None:
        for path in (self.paths.subuid, self.paths.subgid):
            with self.subTest(path=path):
                declared = path.read_text()
                path.write_text("fixture-other-account:1:65536\n")
                self.assertEqual(self.inspect()["subids"], "drifted")
                path.write_text(declared)

    def test_duplicate_account_allocations_report_drift_without_writes(self) -> None:
        for path in (self.paths.subuid, self.paths.subgid):
            declared = path.read_text()
            with self.subTest(path=path):
                path.write_text(declared + f"{self.entry.pw_name}:300000:65536\n")
                before = path.read_bytes()
                self.assertEqual(self.inspect()["subids"], "drifted")
                self.assertEqual(path.read_bytes(), before)
                path.write_text(declared)

    def test_numeric_owner_aliases_share_account_identity_in_both_files(self) -> None:
        fields = list(self.entry)
        fields[3] = self.entry.pw_gid + 7
        self.entry = operations.pwd.struct_passwd(fields)
        self.account_lookup.return_value = self.entry
        for path in (self.paths.subuid, self.paths.subgid):
            declared = path.read_text()
            with self.subTest(path=path):
                path.write_text(declared + f"{self.entry.pw_uid}:300000:65536\n")
                before = path.read_bytes()
                self.assertEqual(self.inspect()["subids"], "drifted")
                self.assertEqual(path.read_bytes(), before)
                path.write_text(declared.replace(self.entry.pw_name, str(self.entry.pw_uid)))
                self.assertEqual(self.inspect()["subids"], "ok")
                path.write_text(declared)

    def test_missing_and_regular_socket_paths_report_missing(self) -> None:
        self.socket_path.unlink()
        self.assertEqual(self.inspect()["socket"], "missing")
        self.socket_path.touch()
        self.assertEqual(self.inspect()["socket"], "missing")

    def test_cli_reports_inactive_and_unavailable_services(self) -> None:
        for state, expected in (("inactive", "inactive"), ("", "unavailable")):
            with self.subTest(state=state):
                self.service_state = state
                self.assertEqual(self.inspect()["service"], expected)

    def test_cli_reports_drifted_and_missing_manager(self) -> None:
        self.manager_state["image"] = "unexpected-image"
        self.assertEqual(self.inspect()["container"], "drifted")
        self.container_missing = True
        self.assertEqual(self.inspect()["container"], "absent")

    def test_cli_reports_absent_and_invalid_registration_without_values(self) -> None:
        for content, expected in (
            ("", "absent"),
            ("[[runners]]\ntoken = 7\n", "invalid"),
            (f'[[runners]]\ntoken = "{self.secret}', "invalid"),
        ):
            with self.subTest(expected=expected):
                self.registration.write_text(content)
                self.assertEqual(self.inspect()["registration"], expected)


if __name__ == "__main__":
    unittest.main()
