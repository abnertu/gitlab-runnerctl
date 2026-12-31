# Commands

`just docs` writes this file from `src/runnerctl/cli.py`. Do not edit it.

```text
usage: runnerctl [-h] [--version] [--verbose] -c FILE [--platform PLATFORM]
                 {validate,check,preflight,plan,reconcile,purge,remove,register,verify,prune-images,prune-volumes,status} ...

Converge dedicated rootless Podman GitLab Runner instances.

positional arguments:
  {validate,check,preflight,plan,reconcile,purge,remove,register,verify,prune-images,prune-volumes,status}
    validate            Validate the instance declarations.
    check               Check the host prerequisites without a change.
    preflight           Check the observable static policy before runtime preparation.
    plan                Show the static policy changes and the deferred runtime checks.
    reconcile           Converge the account, sub-IDs, runtime, configuration, image and service.
    purge               Retire the declared services and public policy.
    remove              Preview the complete removal of an instance, or remove it with `--yes`.
    register            Register the instance with GitLab.
    verify              Verify the service, manager image, socket and a disposable job network.
    prune-images        Remove the images that the instance does not declare.
    prune-volumes       Remove the cache volume pairs that no job changed for the idle time.
    status              Show the account, sub-IDs, socket, service, container and registration.

options:
  -h, --help            show this help message and exit
  --version             show the version and exit
  --verbose             show public native command diagnostics on stderr, and the unchanged items
                        of `plan`; give it before the command
  -c, --config FILE     instance file <instance>.toml, e.g. frontend.toml; repeat per instance; a
                        name starts with a-z and holds at most 18 characters of a-z, 0-9 and -
  --platform PLATFORM   host platform for executable paths: arch or nixos; detected from /etc/os-
                        release by default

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
```

## validate

```text
usage: runnerctl validate [-h]

Validate the instance declarations.

It reads only the instance files, the base files and the CA files.

options:
  -h, --help  show this help message and exit
```

## check

```text
usage: runnerctl check [-h] instance

Check the host prerequisites without a change.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## preflight

```text
usage: runnerctl preflight [-h] instance

Check the observable static policy before runtime preparation.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## plan

```text
usage: runnerctl plan [-h] [--json] instance

Show the static policy changes and the deferred runtime checks.

Each line starts with its kind:
  +  `reconcile` creates this item.
  ~  `reconcile` changes this item.
  =  The item matches the declaration. Only `--verbose` and `--json` show it.
  -  The check is deferred to reconciliation, the content is not observed,
     or `reconcile` keeps the item.

The last line gives the number of changes and of unchanged items.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
  --json      print one list of {kind, text} objects, without colors
```

## reconcile

```text
usage: runnerctl reconcile [-h] instance

Converge the account, sub-IDs, runtime, configuration, image and service.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## purge

```text
usage: runnerctl purge [-h] instance

Retire the declared services and public policy.

Registrations and data stay. The `nixos` platform refuses this command.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## remove

```text
usage: runnerctl remove [-h] [--yes] [--keep-gitlab] instance

Preview the complete removal of an instance, or remove it with `--yes`.

positional arguments:
  instance       name of a declared instance

options:
  -h, --help     show this help message and exit
  --yes          remove the instance; without it, only preview
  --keep-gitlab  leave the runner in GitLab; use it only when the runner is gone there
```

## register

```text
usage: runnerctl register [-h] instance

Register the instance with GitLab.

It takes the token only from GITLAB_RUNNER_TOKEN.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## verify

```text
usage: runnerctl verify [-h] instance

Verify the service, manager image, socket and a disposable job network.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## prune-images

```text
usage: runnerctl prune-images [-h] instance

Remove the images that the instance does not declare.

While a job container runs, it removes nothing and succeeds.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## prune-volumes

```text
usage: runnerctl prune-volumes [-h] [--idle-minutes N] instance

Remove the cache volume pairs that no job changed for the idle time.

While a job container runs, it removes nothing and succeeds.

positional arguments:
  instance          name of a declared instance

options:
  -h, --help        show this help message and exit
  --idle-minutes N  idle time from 1 to 52560000 minutes; default 20160 (14 days)
```

## status

```text
usage: runnerctl status [-h] instance

Show the account, sub-IDs, socket, service, container and registration.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```
