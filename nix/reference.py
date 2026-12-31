"""Write the reference of the commands and of the instance file from their declarations.

`nix/docs.nix` runs it, and adds the page of the NixOS module options.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from collections.abc import Iterator
from pathlib import Path

from runnerctl.cli import COMMANDS, build_parser
from runnerctl.config import IDENTITY_KEYS, PLATFORMS, SCHEMA, Key, Schema

HELP_WIDTH = "100"


def _help(*arguments: str) -> str:
    """What `runnerctl <arguments> --help` prints, in a code block."""
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.suppress(SystemExit):
        build_parser().parse_args([*arguments, "--help"])

    return f"```text\n{output.getvalue().rstrip()}\n```\n"


def commands() -> str:
    """The page of the command line: the help of the program and of each command."""
    intro = "`just docs` writes this file from `src/runnerctl/cli.py`. Do not edit it."
    sections = [f"# Commands\n\n{intro}\n\n{_help()}"]
    sections += [f"## {name}\n\n{_help('--config', 'FILE', name)}" for name in COMMANDS]

    return "\n".join(sections)


def _keys(schema: Schema, prefix: str = "") -> Iterator[tuple[str, Key]]:
    for name, declared in schema.items():
        if isinstance(declared, Key):
            yield prefix + name, declared
        else:
            yield from _keys(declared, f"{prefix}{name}.")


def _required(name: str, key: Key) -> str:
    if name in IDENTITY_KEYS:
        platforms = [
            platform for platform, paths in PLATFORMS.items() if paths["accounts"] == "declared"
        ]

        return "on " + " and ".join(f"`{platform}`" for platform in platforms)

    return "yes" if key.required else "no"


def instance_file() -> str:
    """The page of the instance file: one row for each key."""
    types = {str: "string", int: "integer", list: "array of strings"}
    lines = [
        "# Instance file keys",
        "",
        "`just docs` writes this file from `src/runnerctl/config.py`. Do not edit it.",
        "",
        "| Key | Type | Required | Default | Meaning |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, key in _keys(SCHEMA):
        cells = (f"`{name}`", types[key.type], _required(name, key), key.default, key.description)
        lines.append(f"| {' | '.join(cell.replace('|', '\\|') for cell in cells)} |")

    return "\n".join(lines).replace("|  |", "| |") + "\n"


def main() -> None:
    """Write each page into the directory of the first argument."""
    os.environ["COLUMNS"] = HELP_WIDTH
    target = Path(sys.argv[1])
    (target / "commands.md").write_text(commands(), encoding="utf-8")
    (target / "instance-file.md").write_text(instance_file(), encoding="utf-8")


if __name__ == "__main__":
    main()
