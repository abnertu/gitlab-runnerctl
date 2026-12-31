# Commands

`just docs` writes this file from `src/runnerctl/cli.py`. Do not edit it.

```text
usage: runnerctl [-h] [--version] [--verbose] -c FILE [--platform PLATFORM]
                 {validate,check,preflight,plan,reconcile,purge,remove,register,verify,prune-images,prune-volumes,status} ...

Set up GitLab Runner instances, each with its own system account and its own rootless Podman.

positional arguments:
  {validate,check,preflight,plan,reconcile,purge,remove,register,verify,prune-images,prune-volumes,status}
    validate            Validate the instance declarations.
    check               Check the host prerequisites without a change.
    preflight           Check the account, the sub-ID ranges and the managed files, without a
                        native command.
    plan                Show the changes to the account, the sub-ID ranges and the managed files.
    reconcile           Make the account, sub-IDs, configuration, image and service match the
                        declaration.
    purge               Stop the instance and remove its unit, its CA copies and its registration
                        template.
    remove              Preview the removal of an instance, its data and its runner in GitLab, or
                        do it with `--yes`.
    register            Register the instance with GitLab.
    verify              Verify the registration, service, manager image, socket and a temporary
                        job network.
    prune-images        Remove the images that the instance does not declare.
    prune-volumes       Remove the cache volume pairs that no job changed for the idle time.
    status              Show the account, sub-IDs, socket, service, container and registration.

options:
  -h, --help            show this help message and exit
  --version             show the version and exit
  --verbose             show on stderr the output of native commands that print no secret, and the
                        unchanged items of `plan`; give it before the command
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

Check the account, the sub-ID ranges and the managed files, without a native command.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## plan

```text
usage: runnerctl plan [-h] [--json] instance

Show the changes to the account, the sub-ID ranges and the managed files.

It does not check the network, the images and the containers. `reconcile` checks them.

Each line starts with its kind:
  +  `reconcile` creates this item.
  ~  `reconcile` changes this item.
  =  The item matches the declaration. Only `--verbose` and `--json` show it.
  -  `reconcile` checks this item later or keeps it, or `plan` did not read
     its content. Only `--verbose` and `--json` show each item that every plan
     leaves out. Otherwise, one `Not checked` line stands for them.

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

Make the account, sub-IDs, configuration, image and service match the declaration.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## purge

```text
usage: runnerctl purge [-h] instance

Stop the instance and remove its unit, its CA copies and its registration template.

The account, the registration and the data stay. The `nixos` platform refuses this command.

positional arguments:
  instance    name of a declared instance

options:
  -h, --help  show this help message and exit
```

## remove

```text
usage: runnerctl remove [-h] [--yes] [--keep-gitlab] instance

Preview the removal of an instance, its data and its runner in GitLab, or do it with `--yes`.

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

Verify the registration, service, manager image, socket and a temporary job network.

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
