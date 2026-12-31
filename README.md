# gitlab-runnerctl

Declare isolated GitLab Runner instances in TOML. Each instance gets one system account and one rootless Podman runtime.

[![Validate](https://github.com/abnertu/gitlab-runnerctl/actions/workflows/validate-runner-controller.yml/badge.svg?branch=main)](https://github.com/abnertu/gitlab-runnerctl/actions/workflows/validate-runner-controller.yml?query=branch%3Amain) [![Python](https://img.shields.io/badge/dynamic/toml?url=https%3A%2F%2Fraw.githubusercontent.com%2Fabnertu%2Fgitlab-runnerctl%2Fmain%2Fpyproject.toml&query=%24.project%5B%27requires-python%27%5D&label=Python&logo=python&logoColor=white&color=3776AB)](https://www.python.org/)

![Validate two instances, plan and reconcile one, plan again, then preview its removal](docs/assets/demo.gif)

In the recording, a local HTTPS endpoint stands in for GitLab, and no registration runs.

## What it does

- `validate` rejects a wrong declaration before any host change.
- `plan` lists each change that `reconcile` will make.
- `reconcile` converges the account, the sub-IDs, the trust, the configuration, the manager image and the service.
- Each instance runs one job at a time, as its own account, in its own rootless Podman.
- `prune-images` removes the job images that an instance does not declare.
- `prune-volumes` removes the GitLab cache volumes that no job changed for 14 days.
- `remove` previews the complete removal of an instance, and removes it with `--yes`.

## Install

Requirements:

- Arch Linux or NixOS (see [NixOS](docs/nixos.md));
- Podman 4.2.0 or later, with aardvark-dns later than 1.10.0;
- systemd with user managers;
- Python 3.13 or later, and [host-engine](https://github.com/abnertu/host-engine) at the commit that `flake.lock` holds.

Build it with Nix:

```bash
nix build "github:abnertu/gitlab-runnerctl"
./result/bin/runnerctl --version
```

Without Nix, install host-engine from `main` first:

```bash
pip install git+https://github.com/abnertu/host-engine
pip install git+https://github.com/abnertu/gitlab-runnerctl
```

## Usage

Write one TOML file for each instance, and name it after the environment that it serves.
`frontend.toml` declares the `frontend` instance, which runs as the account `gitlab-runner-frontend`.
Put shared settings in a base file. Each instance names its base with `extends`.

```toml
# common.toml
provider = "gitlab"

[gitlab]
url = "https://gitlab.example"
health_url = "https://gitlab.example/users/sign_in"
```

```toml
# frontend.toml
extends = "common.toml"
uid = 1001
subordinate_id_start = 165536

[runner]
name = "A-frontend-podman"
cpus = "2"
memory = "4g"
shm_size_bytes = 1073741824
default_job_image = "docker.io/library/node:22.22.0-bookworm"
allowed_images = ["docker.io/library/node:*"]
allowed_services = []
```

Pass every instance file on each call, so that runnerctl checks names and IDs across the whole set:

```bash
runnerctl -c frontend.toml -c dotnet.toml validate
sudo runnerctl -c frontend.toml -c dotnet.toml plan frontend
sudo runnerctl -c frontend.toml -c dotnet.toml reconcile frontend
```

Then register the instance with GitLab. The token never goes on the command line.
Read it into the environment, so that it stays out of the shell history:

```bash
read -rs GITLAB_RUNNER_TOKEN && export GITLAB_RUNNER_TOKEN
sudo --preserve-env=GITLAB_RUNNER_TOKEN runnerctl -c frontend.toml -c dotnet.toml register frontend
sudo runnerctl -c frontend.toml -c dotnet.toml verify frontend
```

| Command | Root | Action |
| --- | --- | --- |
| `validate` | no | Validate the instance declarations. It reads only the instance and CA files. |
| `preflight <instance>` | yes | Check observable static policy before runtime preparation. |
| `plan <instance> [--json]` | yes | Show static policy changes and deferred runtime checks. |
| `check <instance>` | yes | Check the host prerequisites. |
| `reconcile <instance>` | yes | Converge the account, sub-IDs, runtime, configuration, image and service. |
| `purge <instance>` | yes | Retire declared services and public policy. Retain registrations and data. |
| `remove <instance> [--yes] [--keep-gitlab]` | yes | Preview the complete removal of an instance. Remove it with `--yes`. |
| `register <instance>` | yes | Register with GitLab, with the token in `GITLAB_RUNNER_TOKEN`. |
| `verify <instance>` | yes | Verify the service, manager image, socket and a disposable job network. |
| `prune-images <instance>` | yes | Remove the images that the instance does not declare. |
| `prune-volumes <instance> [--idle-minutes N]` | yes | Remove the cache volume pairs that no job changed for 14 days, or N minutes. |
| `status <instance>` | yes | Show the account, sub-IDs, socket, service, container and registration. |

## Documentation

| Guide | Content |
| --- | --- |
| [Configuration](docs/configuration.md) | Instance files, base files, each key and the validation rules. |
| [Operation](docs/operation.md) | Plan, reconcile, register, verify, inspect an instance, and prune its images and cache volumes. |
| [Removal](docs/removal.md) | Purge an instance, remove it completely, and recover from an interrupted removal. |
| [Diagnostics](docs/diagnostics.md) | Verbose output, colors, JSON plans and redaction. |
| [NixOS](docs/nixos.md) | The NixOS module, templates, switch behavior and limits. |
| [CI jobs](docs/ci-jobs.md) | Job patterns for the `fullstack` template: tags, toolchains, browsers, services and caches. |

## License

Copyright (C) 2026 abner.

gitlab-runnerctl is free software under the GNU General Public License, version 3 or (at your option) any later version (GPL-3.0-or-later). See [LICENSE](LICENSE).
