"""Command line of runnerctl: parse arguments and dispatch one operation."""

from __future__ import annotations

import argparse
import importlib.metadata
import subprocess
import sys
from pathlib import Path
from typing import Any

from host_engine.output import decorated, styled

from . import diagnostics, operations
from .config import PLATFORMS, detect_platform, load_instances, platform_paths
from .model import RunnerError, validate_instances
from .pruning import IDLE_MINUTES

PACKAGE = "gitlab-runnerctl"
DESCRIPTION = (
    "Set up GitLab Runner instances, each with its own system account and its own rootless Podman."
)


class VersionAction(argparse.Action):
    """Print the installed package version and exit.

    The version is looked up only when the option is given, so a source
    checkout without package metadata still parses every other option.
    """

    def __init__(self, option_strings: list[str], dest: str, **_: object) -> None:
        super().__init__(option_strings, dest, nargs=0, help="show the version and exit")

    def __call__(self, parser: argparse.ArgumentParser, *_: object) -> None:
        """Print `runnerctl <version>` and exit."""
        print(f"runnerctl {importlib.metadata.version(PACKAGE)}")
        parser.exit()


IDLE_MINUTES_MAX = 100 * 365 * 24 * 60
"""Keep the cutoff of `prune-volumes` a date that `find` accepts."""


def _idle_minutes(text: str) -> int:
    """A positive number of minutes of at most 100 years, for argparse."""
    if not text.isdecimal() or not 1 <= int(text) <= IDLE_MINUTES_MAX:
        raise argparse.ArgumentTypeError(
            f"not a number of minutes from 1 to {IDLE_MINUTES_MAX}: {text}"
        )

    return int(text)


EPILOG = """\
Each command except `validate` needs root and takes one instance.

exit status:
  0  The command succeeded.
  1  The command failed, or `remove` showed its preview.
  2  The arguments are invalid.

environment:
  GITLAB_RUNNER_TOKEN  The token for `register`.
  NO_COLOR             Any value disables colors, also an empty one.
  CI                   Any value except an empty one disables colors.
  TERM                 `dumb` disables colors. Redirected output has none.
"""

COMMANDS = {
    "validate": """\
Validate the instance declarations.

It reads only the instance files, the base files and the CA files.""",
    "check": """\
Check the host prerequisites without a change.""",
    "preflight": """\
Check the account, the sub-ID ranges and the managed files, without a native command.""",
    "plan": """\
Show the changes to the account, the sub-ID ranges and the managed files.

It does not check the network, the images and the containers. `reconcile` checks them.

Each line starts with its kind:
  +  `reconcile` creates this item.
  ~  `reconcile` changes this item.
  =  The item matches the declaration. Only `--verbose` and `--json` show it.
  -  `reconcile` checks this item later or keeps it, or `plan` did not read
     its content. Only `--verbose` and `--json` show each item that every plan
     leaves out. Otherwise, one `Not checked` line stands for them.

The last line gives the number of changes and of unchanged items.""",
    "reconcile": """\
Make the account, sub-IDs, configuration, image and service match the declaration.""",
    "purge": """\
Stop the instance and remove its unit, its CA copies and its registration template.

The account, the registration and the data stay. The `nixos` platform refuses this command.""",
    "remove": """\
Preview the removal of an instance, its data and its runner in GitLab, or do it with `--yes`.""",
    "register": """\
Register the instance with GitLab.

It takes the token only from GITLAB_RUNNER_TOKEN.""",
    "verify": """\
Verify the registration, service, manager image, socket and a temporary job network.""",
    "prune-images": """\
Remove the images that the instance does not declare.

While a job container runs, it removes nothing and succeeds.""",
    "prune-volumes": """\
Remove the cache volume pairs that no job changed for the idle time.

While a job container runs, it removes nothing and succeeds.""",
    "status": """\
Show the account, sub-IDs, socket, service, container and registration.""",
}
"""The help of each command; its first line is the summary in the list of commands."""


def build_parser() -> argparse.ArgumentParser:
    """The parser of the command line; the reference shows its help."""
    parser = argparse.ArgumentParser(
        prog="runnerctl",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action=VersionAction)
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="show on stderr the output of native commands that print no secret, and the unchanged items "
        "of `plan`; give it before the command",
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        action="append",
        required=True,
        metavar="FILE",
        help="instance file <instance>.toml, e.g. frontend.toml; repeat per instance; "
        "a name starts with a-z and holds at most 18 characters of a-z, 0-9 and -",
    )
    parser.add_argument(
        "--platform",
        help=f"host platform for executable paths: {' or '.join(PLATFORMS)}; "
        "detected from /etc/os-release by default",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command, description in COMMANDS.items():
        command_parser = subparsers.add_parser(
            command,
            help=description.partition("\n")[0],
            description=description,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        if command == "validate":
            continue

        command_parser.add_argument("instance", help="name of a declared instance")
        if command == "plan":
            command_parser.add_argument(
                "--json",
                action="store_true",
                help="print one list of {kind, text} objects, without colors",
            )

        if command == "prune-volumes":
            command_parser.add_argument(
                "--idle-minutes",
                type=_idle_minutes,
                default=None,
                metavar="N",
                help=f"idle time from 1 to {IDLE_MINUTES_MAX} minutes; "
                f"default {IDLE_MINUTES} ({IDLE_MINUTES // (24 * 60)} days)",
            )

        if command == "remove":
            command_parser.add_argument(
                "--yes", action="store_true", help="remove the instance; without it, only preview"
            )
            command_parser.add_argument(
                "--keep-gitlab",
                action="store_true",
                help="leave the runner in GitLab; use it only when the runner is gone there",
            )

    return parser


def parse_args() -> argparse.Namespace:
    """Parse the command line; argparse exits on invalid arguments."""
    return build_parser().parse_args()


def main() -> int:
    """Run the selected command and return its exit status."""
    args = parse_args()
    with diagnostics.configured(verbose=args.verbose):
        return _dispatch(args)


def _dispatch(args: argparse.Namespace) -> int:
    # Every file loads, even for one instance: IDs and names must not collide.
    instances = load_instances(args.config)
    validate_instances(instances)
    if args.command == "validate":
        print(styled("GitLab Runner configuration is valid", "1;32", color=decorated(sys.stdout)))
        return 0

    platform = platform_paths(args.platform or detect_platform())
    instance = operations.prepare_instance(
        args.instance,
        args.command,
        operations.select_instance(instances, args.instance),
        platform,
    )
    if args.command == "check":
        operations.check(args.instance, instance, platform)
    elif args.command == "preflight":
        operations.preflight(args.instance, instance, platform)
    elif args.command == "plan":
        operations.plan(args.instance, instance, platform, as_json=args.json)
    elif args.command == "status":
        operations.status(args.instance, instance, platform)
    else:
        operations.require_root()
        with operations.operation_lock():
            return _mutate(args, instance, platform)

    return 0


def _mutate(args: argparse.Namespace, instance: dict[str, Any], platform: dict[str, str]) -> int:
    if args.command == "reconcile":
        changed = operations.reconcile(instance, platform)
        print(f"{args.instance}: {'changed' if changed else 'unchanged'}")
    elif args.command == "purge":
        changed = operations.purge(instance, platform)
        print(f"{args.instance}: {'changed' if changed else 'unchanged'}")
    elif args.command == "remove":
        result = operations.remove(
            args.instance, instance, platform, yes=args.yes, keep_gitlab=args.keep_gitlab
        )
        if result == "preview":
            return 1

        print(f"{args.instance}: {result}")
    elif args.command == "register":
        operations.register(instance, platform)
    elif args.command == "verify":
        operations.verify(instance, platform)
        print(f"{args.instance}: verified")
    elif args.command == "prune-images":
        print(f"{args.instance}: {operations.prune_images(instance, platform)}")
    elif args.command == "prune-volumes":
        result = operations.prune_volumes(instance, platform, idle_minutes=args.idle_minutes)
        print(f"{args.instance}: {result}")

    return 0


def main_cli() -> None:
    """Console entry point: report `RunnerError`, timeouts and I/O errors briefly."""
    try:
        sys.exit(main())
    except subprocess.TimeoutExpired:
        print(
            "runnerctl: operation timed out; rerun the selected operation",
            file=sys.stderr,
        )
        sys.exit(1)
    except (RunnerError, KeyError, ValueError, OSError, ImportError) as error:
        print(f"runnerctl: {diagnostics.redacted(str(error))}", file=sys.stderr)
        sys.exit(1)
