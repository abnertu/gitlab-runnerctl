# Operation

```bash
runnerctl -c frontend.toml -c dotnet.toml [--platform arch|nixos] [--verbose] <command> [instance]
```

Pass every instance file on each call, so that runnerctl checks names and IDs across the whole set.
The platform selects the host executable paths. When you omit it, runnerctl reads it from `/etc/os-release`.
Each command except `validate` needs root.
The commands that change the host take the lock `/run/lock/runnerctl.lock`, so only one of them runs at a time.

## Plan

Run `preflight <instance>` before installation or runtime preparation.
Run `plan <instance>` to list the static policy changes. Use `plan --json` for a list of `{kind, text}` observations.

| Kind | Meaning |
| --- | --- |
| `+` | `reconcile` creates this item. |
| `~` | `reconcile` changes this item. |
| `=` | The item matches the declaration. |
| `-` | The check is deferred to reconciliation, or the content is not observed. |

These commands inspect account identity, subordinate allocations, public policy and pending markers.
They run no native runtime command.
They inspect registration-file metadata without reading registration contents.
A matching file mode does not establish matching configuration or registration.
A deferred `-` observation does not claim runtime readiness, and it does not skip reconciliation.

## Reconcile

Run `check <instance>` to check the host prerequisites without a change.
Run `reconcile <instance>` to converge the instance. It does these steps in order:

1. It checks the prerequisites.
2. It prepares the account, the sub-IDs and the runtime.
3. It reconciles the trust and the configuration.
4. It prepares the user services.
5. It prepares the manager image.
6. It converges the Runner service.

It prints `<instance>: changed` or `<instance>: unchanged`.
Reconciliation checks password locks, native commands, networking, GitLab health, services, images and containers.
It checks static ownership again before any native preparation.
Restore a missing home of an existing account before reconciliation.

A `reconcile` can fail after its first trust, configuration, unit, image or service change. It then leaves a pending marker.
The next `reconcile` restarts or starts the service, and then clears the marker.

## Register

The token never goes on the command line. Read it into the environment, so that it stays out of the shell history:

```bash
read -rs GITLAB_RUNNER_TOKEN && export GITLAB_RUNNER_TOKEN
sudo --preserve-env=GITLAB_RUNNER_TOKEN runnerctl -c frontend.toml register frontend
```

`register` takes the token only from `GITLAB_RUNNER_TOKEN`.

## Verify and inspect

Run `verify <instance>` to verify the service, the manager image, the socket and a disposable job network.
The job network check retries over IPv4 only after a failed lookup, and it reports that pass.

Run `status <instance>` to show one line of state:

```text
frontend: account=present, subids=ok, socket=present, service=active, container=matches-declaration, registration=absent
```

## Stop or remove an instance

See [Removal](removal.md) for `purge` and `remove`.
