# Operation

[Commands](reference/commands.md) lists each command with its options, exit status and environment.

Pass every instance file on each call, so that runnerctl checks names and IDs across the whole set.
The commands that change the host take the lock `/run/lock/runnerctl.lock`, so only one of them runs at a time.
runnerctl runs each command as the Runner account through `setpriv`, without a PAM session.
The PAM session modules of the host, such as `pam_limits` and `pam_umask`, do not apply to these commands.

## Plan

Run `preflight <instance>` to check for conflicts, such as a file of another owner.
Run `plan <instance>` to do the same check and list the changes.
[`plan`](reference/commands.md#plan) explains the kind of each line.

Both commands read the account, the sub-ID ranges, the managed files and the pending markers. They run no native command.
They read only the owner and the mode of `config.toml`, because its content holds the token.
So a plan with no change does not prove that this content, the image and the service match.
Run `reconcile` to check them.

## Reconcile

Run `check <instance>` to check the host prerequisites without a change.
Run `reconcile <instance>` to make the instance match its declaration. It does these steps in order:

1. It checks the prerequisites.
2. It prepares the account, the sub-IDs and the runtime.
3. It updates the CA trust and the configuration, and removes the CA copies of an [old GitLab host](removal.md#old-gitlab-host).
4. It prepares the user services.
5. It prepares the manager image.
6. It starts the Runner service, or restarts it after a change.

A changed configuration, unit or manager image restarts the service. The manager then has 30 seconds to finish its job.
Before each start of the manager, the unit removes the job containers of the manager before it, because no new manager continues their jobs.
This also applies to a crash of the manager and to a reboot. The cache volumes stay.
A failed removal does not stop the start. The journal of the user unit shows it.

It prints `<instance>: changed` or `<instance>: unchanged`.
Before that line, stdout has one `keep` line for each CA copy or directory of an [old GitLab host](removal.md#old-gitlab-host) that stays.
Each line gives the paths and the reason. `plan` shows the same lines with the kind `-`.
`reconcile` stops when the home of an existing account is missing. Restore the home first.
With a declared CA, `reconcile` refuses an existing [registry certificate directory](removal.md#directory-of-an-operator) with other metadata.

A `reconcile` can fail after its first trust, configuration, unit, image or service change. It then leaves a pending marker.
The next `reconcile` restarts or starts the service, and then clears the marker.

## Register

The token never goes on the command line. Read it into the environment, so that it stays out of the shell history:

```bash
read -rs GITLAB_RUNNER_TOKEN && export GITLAB_RUNNER_TOKEN
sudo --preserve-env=GITLAB_RUNNER_TOKEN runnerctl -c frontend.toml register frontend
```

## Verify and inspect

Run `verify <instance>` to verify the registration, the service, the manager image, the socket and a temporary job network.
It fails when the instance has no registration.
The job network check ignores `/etc/hosts` of the host, as a job container does.
It retries over IPv4 only after a failed lookup, and it reports that pass.

Run `status <instance>` to show one line of state:

```text
frontend: account=present, subids=ok, socket=present, service=active, container=matches-declaration, registration=absent
```

## Prune images

With the pull policy `if-not-present`, each image that a job pulls stays. Old manager and helper images also stay after an upgrade.
Run `prune-images <instance>` to remove the images that the instance does not declare.
It keeps these images in the store of the instance:

- the manager image;
- the validation image;
- the default job image;
- each helper image of the manager version, such as `gitlab-runner-helper:x86_64-v18.10.1`.

It removes each other image without `--force`. Podman keeps an image that a container uses, or that has child images.
It prints `<instance>: pruned <count> images` or `<instance>: unchanged`.

While a job container runs, `prune-images` prints `<instance>: skipped, a job container runs`.
A job that starts during a prune can lose its image before Podman creates its container. That job fails one time. Retry it.

On Arch, schedule `prune-images` for each instance yourself, for example with a systemd timer.
On NixOS, a weekly timer runs it. See [NixOS](nixos.md#prune-images-and-cache-volumes).

## Prune cache volumes

GitLab Runner keeps two cache volumes for each project, runner and protected state.
One volume holds the clone in `/builds`. The other volume holds the `cache:` archives in `/cache`.
GitLab Runner does not remove them by itself.

Run `prune-volumes <instance>` to remove each pair of cache volumes that no job changed for the idle time.
[`--idle-minutes`](reference/commands.md#prune-volumes) sets the idle time.
It prints `<instance>: pruned <count> volumes` or `<instance>: unchanged`.

- It acts only on volumes named `runner-<hash>-cache-<hash>`, with or without the suffix `-protected`.
- It removes each volume of an idle pair.
- A job changes a pair when it writes into it or extracts its cache. Each change sets the status-change time of the files.
- It removes each volume without `--force`. Podman keeps a volume that a container uses, so one volume of a pair can stay.

A short idle time also removes the pairs of active projects that no job changed in that time.
Use a short idle time only on a store whose caches can go.

The next job of a pruned project clones its repository again and runs without its cache one time.
A job with `GIT_STRATEGY: none` and no `cache:` can leave its pair unchanged. That pair goes after the idle time.

While a job container runs, `prune-volumes` prints `<instance>: skipped, a job container runs`.

On Arch, schedule `prune-volumes` after `prune-images` for each instance.
On NixOS, the weekly timer runs both commands.

## Stop or remove an instance

See [Removal](removal.md) for `purge` and `remove`.
