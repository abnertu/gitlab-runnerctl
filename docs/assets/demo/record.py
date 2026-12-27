# pyright: strict
"""Record the demo GIF in a disposable Arch Linux VM, from a pushed commit."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

MEDIA = Path(__file__).resolve().parent
ASSETS = MEDIA.parent
REPO = MEDIA.parents[2]
GUEST = MEDIA / "guest"
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "gitlab-runnerctl-demo"

IMAGE_URL = "https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2"
ADAPTER_URL = "https://github.com/abnertu/nix-adapter/archive/{rev}.tar.gz"
MEMORY_MIB = 4096
ENTER = """Type 'source "$RUNNERCTL_DEMO_ENTER"'"""
TYPED = re.compile(r'Type "(.*)"')
WIDTH, HEIGHT = 1200, 600
SECONDS, SIZE = 45, 2_000_000
GIF_FILTER = (
    "fps=8,split[a][b];[a]palettegen=max_colors=32:stats_mode=diff[p];"
    "[b][p]paletteuse=dither=none:diff_mode=rectangle"
)

SEED = """#cloud-config
hostname: demo
users:
  - name: demo
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    lock_passwd: true
    ssh_authorized_keys:
      - {key}
"""

# Runs as root in the stock image. The upgrade can install a new kernel, so the
# base powers off afterward and each recording boots that kernel.
BASE_ROOT = """
pacman -Syu --noconfirm --needed podman aardvark-dns
# The guest has no time server to wait for; the unit delays each boot.
systemctl mask --quiet systemd-time-wait-sync.service
"""

# Session shell of the tape: the prompt, the declarations and one status line
# for each command.
RC = """PS1='$ '
unset HISTFILE
PROMPT_COMMAND='s=$?; printf "%s\\t%s\\n" "$s" \
"$(HISTTIMEFORMAT= history 1 | sed "s/^ *[0-9]* *//")" >>/home/demo/status'
cd /etc/runnerctl
"""


class Rejected(Exception):
    """A gate refused the recording; nothing is published."""


@dataclass(frozen=True)
class Beat:
    """One typed command and what its output must hold."""

    command: str
    nonzero: bool = False
    # Lines that the output holds, in this order.
    shows: tuple[str, ...] = ()
    # The number of `+` and `~` lines of a plan. None: the beat is no plan.
    changes: int | None = None


def story(version: str) -> tuple[Beat, ...]:
    """The commands of demo.tape, with the output that each must show."""
    present = (
        "frontend: account=present, subids=ok, socket=present, service=active,"
        " container=matches-declaration, registration=absent"
    )

    return (
        Beat("runnerctl --version", shows=(f"runnerctl {version}",)),
        Beat("alias rc='sudo runnerctl -c frontend.toml -c dotnet.toml'"),
        Beat("rc validate", shows=("GitLab Runner configuration is valid",)),
        Beat("rc plan frontend", shows=("frontend Runner plan: 18 changes.",), changes=18),
        Beat("rc reconcile frontend", shows=("frontend: changed",)),
        Beat("rc status frontend", shows=(present,)),
        Beat("rc plan frontend", shows=("frontend Runner plan: 0 changes.",), changes=0),
        Beat(
            "rc remove frontend",
            nonzero=True,
            shows=(
                "- delete account gitlab-runner-frontend",
                "rerun with --yes to remove frontend",
            ),
        ),
    )


def run(
    *command: str,
    stdin: str | bytes | None = None,
    capture: bool = False,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run one command; its output goes to the terminal unless captured."""
    data = stdin.encode() if isinstance(stdin, str) else stdin

    return subprocess.run(
        command,
        input=data,
        stdin=subprocess.DEVNULL if data is None else None,
        stdout=subprocess.PIPE if capture else None,
        check=check,
        env=env,
        timeout=3600,
    )


def git(*arguments: str) -> str:
    """The output of a Git command in this repository."""
    return run("git", "-C", str(REPO), *arguments, capture=True).stdout.decode().strip()


@dataclass(frozen=True)
class Guest:
    """A running VM, reached as the account `demo` on a loopback port."""

    port: int

    def ssh(self, *options: str) -> list[str]:
        """The SSH command line for the guest, without host configuration."""
        return [
            *("ssh", "-q", "-F", "/dev/null", "-i", str(CACHE / "key"), "-p", str(self.port)),
            *("-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none"),
            *("-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"),
            *("-o", "ConnectTimeout=5", *options, "demo@127.0.0.1"),
        ]

    def sh(self, script: str, *, stdin: bytes | None = None, check: bool = True) -> str:
        """Run a Bash script in the guest and return its output."""
        command = f"bash -euo pipefail -c {shlex.quote(script)}"
        result = run(*self.ssh(), command, stdin=stdin, capture=True, check=check)

        return result.stdout.decode()

    def wait(self) -> None:
        """Wait until the guest answers and its boot has ended."""
        for _ in range(90):
            if run(*self.ssh(), "true", capture=True, check=False).returncode == 0:
                break

            time.sleep(2)
        else:
            raise Rejected("The guest did not answer on SSH")

        self.sh("cloud-init status --wait >/dev/null", check=False)
        state = self.sh("systemctl is-system-running --wait", check=False).strip()
        if state not in ("running", "degraded"):
            raise Rejected(f"The guest ended its boot as {state}")


@contextmanager
def booted(disk: Path, log: Path) -> Generator[tuple[Guest, subprocess.Popen[bytes]]]:
    """Boot a disk under KVM with user-mode networking; stop the VM at the end."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]

    process = subprocess.Popen(
        [
            *("qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host"),
            *("-smp", "4", "-m", str(MEMORY_MIB)),
            *("-drive", f"file={disk},if=virtio,format=qcow2"),
            *("-drive", f"file={CACHE / 'seed.iso'},if=virtio,format=raw,readonly=on"),
            *("-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{port}-:22"),
            *("-device", "virtio-net-pci,netdev=n0", "-device", "virtio-rng-pci"),
            *("-display", "none", "-serial", f"file:{log}"),
        ],
        stdin=subprocess.DEVNULL,
    )
    try:
        guest = Guest(port)
        guest.wait()
        yield guest, process
    finally:
        process.terminate()
        process.wait()


def overlay(backing: Path, disk: Path) -> None:
    """Create a copy-on-write disk over a backing image."""
    disk.unlink(missing_ok=True)
    options = ("-f", "qcow2", "-b", str(backing), "-F", "qcow2")
    run("qemu-img", "create", "-q", *options, str(disk), "16G")


def fetch_image(image: Path) -> None:
    """Download the official Arch Linux cloud image and check its SHA-256."""
    partial = image.with_suffix(".partial")
    run("curl", "-fL", "--retry", "3", "-C", "-", "-o", str(partial), IMAGE_URL)
    listed = run("curl", "-fsSL", f"{IMAGE_URL}.SHA256", capture=True).stdout.decode()
    with partial.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()

    if digest != listed.split()[0]:
        partial.unlink()
        raise Rejected("The cloud image does not match its published SHA-256")

    partial.rename(image)


def write_seed(work: Path) -> None:
    """Create a throwaway SSH key and the cloud-init seed that trusts it."""
    for name in ("key", "key.pub"):
        (CACHE / name).unlink(missing_ok=True)

    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "demo", "-f", str(CACHE / "key"))
    seed = work / "seed"
    seed.mkdir()
    (seed / "user-data").write_text(SEED.format(key=(CACHE / "key.pub").read_text().strip()))
    (seed / "meta-data").write_text("instance-id: runnerctl-demo\nlocal-hostname: demo\n")
    files = (str(seed / "user-data"), str(seed / "meta-data"))
    options = ("-o", str(CACHE / "seed.iso"), "-V", "cidata", "-J", "-r")
    run("xorriso", "-report_about", "SORRY", "-as", "mkisofs", *options, *files, capture=True)


def build_base(work: Path) -> None:
    """Build the base disk: the cloud image with Podman and current packages."""
    image = CACHE / "arch.qcow2"
    if not image.is_file():
        fetch_image(image)

    write_seed(work)
    building = CACHE / "base.building.qcow2"
    overlay(image, building)
    with booted(building, work / "base.log") as (guest, process):
        guest.sh(f"sudo bash -euo pipefail -c {shlex.quote(BASE_ROOT)}")
        guest.sh("sudo systemctl poweroff", check=False)
        process.wait(timeout=180)

    building.rename(CACHE / "base.qcow2")


def prepare(guest: Guest, sha: str) -> None:
    """The hidden setup: runnerctl of the recorded commit, the endpoint, the declarations."""
    lock = json.loads((REPO / "flake.lock").read_text())
    adapter = ADAPTER_URL.format(rev=lock["nodes"]["nix-adapter"]["locked"]["rev"])
    guest.sh("mkdir -p /tmp/demo/guest /tmp/demo/src")
    source = run("git", "-C", str(REPO), "archive", "--format=tar", sha, capture=True).stdout
    guest.sh("tar -x -C /tmp/demo/src", stdin=source)
    files = run("tar", "-c", "-C", str(GUEST), ".", capture=True).stdout
    guest.sh("tar -x --no-same-owner -C /tmp/demo/guest", stdin=files)
    guest.sh(f"sudo bash /tmp/demo/guest/setup.sh /tmp/demo/src {shlex.quote(adapter)}")
    guest.sh("cat >/home/demo/rc", stdin=RC.encode())


def typed_commands(tape: str) -> list[str]:
    """The visible commands of a tape, all typed inside the guest.

    The first typed line must be the hidden line that enters the guest.
    The only other hidden line is `clear`.
    """
    hidden, entered, commands = False, False, list[str]()
    for line in tape.splitlines():
        if line in ("Hide", "Show"):
            hidden = line == "Hide"
        elif line.startswith("Type"):
            match = TYPED.fullmatch(line)
            if not entered:
                if line != ENTER or not hidden:
                    raise Rejected("The tape must enter the guest first, hidden")

                entered = True
            elif match is None or hidden != (match[1] == "clear"):
                raise Rejected(f"Unsupported typed text in the tape: {line}")
            elif not hidden:
                commands.append(match[1])

    return commands


def source_commit(rehearse: bool) -> str:
    """The commit to record: a clean tree whose HEAD is on origin/main."""
    if git("status", "--porcelain"):
        raise Rejected("The worktree is dirty; commit first")

    ancestor = ("merge-base", "--is-ancestor", "HEAD", "origin/main")
    pushed = run("git", "-C", str(REPO), *ancestor, capture=True, check=False)
    if pushed.returncode != 0 and not rehearse:
        raise Rejected("HEAD is not on origin/main; push the recorder first")

    return git("rev-parse", "HEAD")


def render(guest: Guest, work: Path) -> Path:
    """Run the tape in VHS and reduce its GIF to 8 frames each second."""
    # VHS builds its GIF from exact frames. A video adds noise that defeats
    # the GIF compression.
    frames, gif = work / "demo.vhs.gif", work / "demo.gif"
    tape = work / "demo.tape"
    tape.write_text(f'Output "{frames}"\n{(MEDIA / "demo.tape").read_text()}')
    session = work / "session.sh"
    session.write_text(shlex.join([*guest.ssh("-tt"), "bash --rcfile /home/demo/rc"]) + "\n")
    enter = work / "enter.sh"
    # `script` writes its command into the transcript, so the command names no path.
    enter.write_text(
        "script --quiet --flush --append"
        f""" --command 'sh "$RUNNERCTL_DEMO_SESSION"' {shlex.quote(str(work / "transcript"))}\n"""
    )
    environment = dict(
        os.environ, RUNNERCTL_DEMO_ENTER=str(enter), RUNNERCTL_DEMO_SESSION=str(session)
    )
    run("vhs", "--quiet", str(tape), env=environment)
    (work / "status").write_text(guest.sh("cat /home/demo/status"))
    run("ffmpeg", "-v", "error", "-y", "-i", str(frames), "-filter_complex", GIF_FILTER, str(gif))

    return gif


def clean(raw: str) -> str:
    """A transcript as the terminal showed it at last, without controls."""
    raw = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", raw)
    raw = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", raw)
    raw = re.sub(r"\x1b[()][0-9A-Za-z]|\x1b[=>78]|\x00", "", raw)
    lines = list[str]()
    for line in raw.replace("\r\n", "\n").split("\n"):
        parts = [part for part in line.split("\r") if part.strip()]
        lines.append(parts[-1].rstrip() if parts else "")

    return "\n".join(lines)


def identifiers(text: str, account: str, hostname: str) -> list[str]:
    """Each maintainer identifier that a cleaned transcript holds."""
    patterns = [
        "-dirty",
        rf"/home/{re.escape(account)}\b",
        rf"C:\\Users\\{re.escape(account)}\b",
        rf"\b{re.escape(account)}@",
        rf"@{re.escape(hostname)}\b",
        r"\b(?!git@)[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b",
    ]
    found = list[str]()
    for pattern in patterns:
        found += [match[0] for match in re.finditer(pattern, text, re.IGNORECASE)]

    return found


def check_statuses(status: str, beats: tuple[Beat, ...]) -> None:
    """Accept only the expected exit status of each typed command."""
    recorded = [line.split("\t", 1) for line in status.splitlines()]
    # The first prompt of a session writes a line without a command.
    ran = [(command, code) for code, command in recorded if command not in ("", "clear")]
    if [command for command, _ in ran] != [beat.command for beat in beats]:
        raise Rejected("The recorded commands differ from the tape")

    for (command, code), beat in zip(ran, beats, strict=True):
        if (code != "0") != beat.nonzero:
            raise Rejected(f"`{command}` ended with status {code}")


def check_story(text: str, beats: tuple[Beat, ...]) -> None:
    """Accept only a transcript that holds each beat with its output."""
    outputs = list[tuple[str, list[str]]]()
    for line in text.splitlines():
        if line.startswith("$ ") and line != "$ clear":
            outputs.append((line[2:], []))
        elif outputs:
            outputs[-1][1].append(line.strip())

    if [command for command, _ in outputs] != [beat.command for beat in beats]:
        raise Rejected("The transcript commands differ from the tape")

    for (command, lines), beat in zip(outputs, beats, strict=True):
        rest = iter(lines)
        if not all(shown in rest for shown in beat.shows):
            raise Rejected(f"`{command}` did not show its expected output")

        changes = sum(1 for line in lines if re.match(r"[+~] ", line))
        if beat.changes is not None and changes != beat.changes:
            raise Rejected(f"`{command}` listed {changes} changes")


def check_budget(gif: Path) -> str:
    """Reject a GIF outside its size, duration or byte budget."""
    entries = "stream=width,height:format=duration,size"
    command = ("ffprobe", "-v", "error", "-show_entries", entries, "-of", "json", str(gif))
    probe = run(*command, capture=True)
    data = json.loads(probe.stdout)
    width, height = data["streams"][0]["width"], data["streams"][0]["height"]
    seconds, size = float(data["format"]["duration"]), int(data["format"]["size"])
    summary = f"demo.gif: {width}x{height}, {seconds:.1f} s, {size} bytes"
    if (width, height) != (WIDTH, HEIGHT):
        raise Rejected(f"{summary}; expected {WIDTH}x{HEIGHT}")

    if seconds > SECONDS or size > SIZE:
        raise Rejected(f"{summary}; the budget is {SECONDS} s and {SIZE} bytes")

    return summary


def record(work: Path, sha: str) -> Path:
    """Boot a new disk over the base, run the hidden setup and the tape."""
    CACHE.mkdir(parents=True, exist_ok=True)
    if not (CACHE / "base.qcow2").is_file():
        build_base(work)

    # /tmp can be a tmpfs, where a disk counts as memory.
    disk = CACHE / f"run-{os.getpid()}.qcow2"
    overlay(CACHE / "base.qcow2", disk)
    try:
        with booted(disk, work / "run.log") as (guest, _):
            prepare(guest, sha)
            return render(guest, work)
    finally:
        disk.unlink(missing_ok=True)


def check_recording(work: Path, gif: Path, beats: tuple[Beat, ...]) -> None:
    """Run the status, story, identifier and budget gates on one run."""
    text = clean((work / "transcript").read_text(errors="replace"))
    check_statuses((work / "status").read_text(), beats)
    check_story(text, beats)
    account = pwd.getpwuid(os.getuid()).pw_name
    if identifiers(text, account, socket.gethostname()):
        raise Rejected("A maintainer identifier reached the transcript")

    print(check_budget(gif))


def keep(work: Path, out: Path) -> None:
    """Copy the GIF, the transcript and the status file of a run."""
    out.mkdir(parents=True, exist_ok=True)
    for name in ("demo.gif", "transcript", "status"):
        if (work / name).is_file():
            shutil.copyfile(work / name, out / name)


def parse_args() -> tuple[Path | None, bool]:
    """Parse the options and require each host tool."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="keep the GIF, the transcript and the status file")
    parser.add_argument(
        "--rehearse",
        action="store_true",
        help="record an unpushed commit into --out; publish nothing",
    )
    args = parser.parse_args()
    out: Path | None = args.out
    rehearse: bool = args.rehearse
    if rehearse and out is None:
        parser.error("--rehearse needs --out")

    tools = ("git", "qemu-system-x86_64", "qemu-img", "xorriso", "ssh", "ssh-keygen", "curl")
    for tool in (*tools, "tar", "script", "vhs", "ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            parser.error(f"{tool} is not on PATH")

    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        parser.error("/dev/kvm is not usable by this account")

    return out, rehearse


def main() -> None:
    """Record the GIF and publish it only after every gate passes."""
    out, rehearse = parse_args()
    version: str = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    beats = story(version)
    if typed_commands((MEDIA / "demo.tape").read_text()) != [beat.command for beat in beats]:
        raise Rejected("demo.tape differs from its story")

    sha = source_commit(rehearse)
    with tempfile.TemporaryDirectory(prefix="runnerctl-demo-") as directory:
        work = Path(directory)
        try:
            gif = record(work, sha)
            check_recording(work, gif, beats)
        finally:
            if out is not None:
                keep(work, out)

        if not rehearse:
            shutil.copyfile(gif, ASSETS / "demo.gif")

    if rehearse:
        print(f"Rehearsed commit {sha}; nothing published")
    else:
        print(f"Recorded from commit {sha}. Inspect the frames before committing")


if __name__ == "__main__":
    try:
        main()
    except Rejected as rejected:
        raise SystemExit(f"{rejected}; nothing published") from None
    except subprocess.CalledProcessError as failed:
        command = shlex.join(str(part) for part in failed.cmd)
        raise SystemExit(f"{command} failed; nothing published") from None
