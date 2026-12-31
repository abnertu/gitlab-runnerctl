# Record the demo

[record.py](record.py) records the README GIF in a temporary Arch Linux VM.
It needs no sudo, and it changes no account, network or service of the host.

| GIF | Tape | Story |
| --- | --- | --- |
| `docs/assets/demo.gif` | [demo.tape](demo.tape) | Show an instance file. Show the status before and after `reconcile`. Plan again: no change. |

## Record

The host needs KVM, QEMU, `xorriso`, OpenSSH, curl, Git, `script` from util-linux and Nix.
[VHS](https://github.com/charmbracelet/vhs) and ffmpeg come from the nixpkgs revision that `flake.lock` pins.

1. Commit the recorder, the tape and `guest/`. Push the commit to `main`.
2. Run the recorder from the repository root:

   ```bash
   nix shell --inputs-from . nixpkgs#vhs nixpkgs#ffmpeg -c python3 docs/assets/demo/record.py
   ```

3. Inspect the first, the middle and the last frame of the GIF.
4. Commit the GIF. Write `Recorded from commit <sha>.` in the commit body, with the commit that the recorder printed.

Never run the recorder automatically.

| Option | Effect |
| --- | --- |
| `--out DIR` | Also copy the GIF, the transcript and the status file to `DIR`. |
| `--rehearse` | Record a commit that is not on `origin/main` into `--out`. Publish nothing. |

## What a run does

1. It stops unless the worktree is clean and `HEAD` is an ancestor of `origin/main`.
2. It builds the base disk when that disk is absent.
3. It boots a new copy-on-write disk over the base, with 4 GiB of memory and user-mode networking.
4. It runs the hidden setup.
5. It runs the tape in VHS. ffmpeg reduces the GIF to 8 frames each second and one palette of 256 colors.
6. It stops the VM and deletes the disk.
7. It runs the [checks](#checks). Then it replaces the GIF.

The base disk is the official Arch Linux cloud image with current packages, Podman and aardvark-dns.
The recorder checks the downloaded image against its published SHA-256.
cloud-init creates the account `demo` on the host `demo`, with a throwaway SSH key.
The image, the base disk and the key stay in `$XDG_CACHE_HOME/gitlab-runnerctl-demo` after a run.
Remove that directory to start from a new image:

```bash
rm -r "${XDG_CACHE_HOME:-$HOME/.cache}/gitlab-runnerctl-demo"
```

The hidden setup runs [guest/setup.sh](guest/setup.sh) as root in the guest:

1. It installs runnerctl of the recorded commit into a virtual environment, with the host-engine revision of `flake.lock`.
2. It creates a throwaway CA and a server certificate for `gitlab.demo.test`.
3. It starts [guest/health.py](guest/health.py), which answers each HTTPS GET on the loopback address with 200.
4. It copies the CA certificate and the instance files of `guest/` to `/etc/runnerctl`.
5. It starts a local image registry with the manager image, and declares it as the mirror of Docker Hub.

## Limits of the recording

- No GitLab exists in the guest, and no registration runs. The status shows `registration=absent`.
- The health endpoint stands in for the GitLab sign-in page. It is a real HTTPS server with a real certificate chain.
- `reconcile` pulls the manager image from the local mirror. A first pull from Docker Hub takes longer.
- Each command plays at its real speed.

## Checks

The first, hidden line of the tape enters the guest over SSH under `script`.
The transcript is a file on the host. The session writes one status line for each command.
When a check fails, the recorder publishes nothing.

- **Tape.** The hidden entry line comes first. Each visible typed line is a command of the story in `record.py`.
- **Statuses.** Each command ended with status 0.
- **Story.** The transcript holds each command with its expected output. The plan lists no change.
- **Identifiers.** The transcript, without terminal controls, holds none of the patterns below.
- **Budget.** The GIF is 1200x600, at most 30 seconds and at most 1.5 MB.

The identifier check searches for these patterns, with the account and the hostname of the maintainer:

- `-dirty`
- `/home/<account>` and `C:\Users\<account>`
- `<account>@` and `@<hostname>`
- An email address other than `git@<host>`

It has no exception list.
