# Changelog

## 0.12.0 (2026-12-28)

Read this before the upgrade:

- The first `reconcile` (on NixOS: the first switch) restarts each Runner once, because its unit changes. A running job is lost. Pause the runners in GitLab and wait for their jobs first.
- Run `reconcile` before you run `purge` with this version. `purge` refuses the unit of an older version.
- `purge` now removes the job containers of the Runner, running or stopped. The unit also removes them before each start of the manager. Containers of other tools and all volumes stay.
- NixOS: upgrade first, and drop an instance in a later switch. A generation of v0.11.0 or older cannot withdraw an instance.
- NixOS: a rollback to v0.11.0 or older stops each Runner, and a running job is lost. The switch starts each Runner again.

### Features

- **nix**: Withdraw an instance that the configuration drops

### Fixes

- **operations**: Remove the job containers of a purged Runner (breaking)
- **operations**: Let a purged manager report its running job
- **service**: Remove the job containers of the manager before each start

### Documentation

- **agents**: Align the instructions with the current template
- **nixos**: Generate the reference of the module options

## 0.11.0 (2026-12-27)

### Fixes

- **operations**: Remove the CA copies of an old GitLab host
- **operations**: Refuse a registry directory with other metadata (breaking)

## 0.10.2 (2026-12-27)

### Fixes

- **operations**: Check the job network as a job container sees it

## 0.10.1 (2026-12-22)

### Fixes

- **operations**: Run Runner commands without a PAM session
- **pruning**: Remove each image one time
- **nix**: Check the shared settings without instances

### Documentation

- Describe setpriv and warn about a short idle time

## 0.10.0 (2026-12-22)

### Features

- **pruning**: Add prune-volumes and run it in the renamed weekly prune (breaking)

## 0.9.0 (2026-12-22)

### Features

- **pruning**: Add prune-images and a weekly NixOS timer

## 0.8.0 (2026-12-17)

### Features

- **removal**: Allow remove on nixos

## 0.7.0 (2026-12-17)

### Features

- **nix**: Validate the instance files at build time (breaking)

### Fixes

- **config**: Accept only plain decimals from 0.01 to 1000 as CPU limits (breaking)

## 0.6.0 (2026-12-17)

### Features

- **config**: Add runner.service_cpus and runner.service_memory
- **templates**: Tune frontend and dotnet, add the fullstack template (breaking)

### Fixes

- **config**: Render services_limit = 0 when allowed_services is empty (breaking)

### Documentation

- Describe the service keys, the fullstack template and CI job patterns

## 0.5.0 (2026-12-16)

### Features

- **platform**: Add the nixos platform with host-allocated account IDs
- **templates**: Add the frontend and dotnet Runner templates
- **nix**: Add a NixOS module, nix fmt and lint for every Nix file

### Fixes

- **ci**: Publish a release only after its commit validates

### Documentation

- **readme**: Drop the recorder link and the speed from the demo caption
- **license**: State the license as GPL-3.0-or-later
- Describe the NixOS module, the templates and optional IDs

## 0.4.6 (2026-12-09)

### Fixes

- **ca**: Remove the registry certificate directory on withdrawal

### Documentation

- **license**: License the project under GPL-3.0
- **demo**: Record the demo in a disposable VM
- Show a reconcile in the demo and split the README into guides

## 0.4.5 (2026-12-03)

### Documentation

- **removal**: Clarify manual trust recovery

## 0.4.4 (2026-12-03)

### Fixes

- **removal**: Refresh trust on a retry after an interrupted CA removal

## 0.4.3 (2026-11-17)

### Fixes

- **retirement**: Stop a unit that waits to restart

## 0.4.2 (2026-11-17)

### Fixes

- **operations**: Run account commands from / and extend image pulls
- **verify**: Report an IPv4-only job network pass
- **removal**: Wait for zombies and name them in the error

### Documentation

- Follow the gitlab-runnerctl repo rename
- **removal**: Say when to refresh trust by hand

## 0.4.1 (2026-11-17)

### Fixes

- **verify**: Retry the job network check over IPv4

## 0.4.0 (2026-11-16)

### Features

- **cli**: Color text plans and validation on terminals
- **operations**: Pass stdin to native commands and name removal tools
- **removal**: Remove a Runner instance completely

### Refactoring

- **operations**: Share the Runner session environment

### Documentation

- **demo**: Show real configured runner plans

## 0.3.0 (2026-11-10)

### Features

- **inspection**: Add tokenless static previews
- **retirement**: Retire declared Runner policy explicitly
- **diagnostics**: Preserve safe native command output

### Fixes

- **status**: Recognize numeric subordinate ID ownership

## 0.2.0 (2026-11-05)

### Features

- Report the version and read it from pyproject.toml alone

### Refactoring

- Adopt nix-adapter v0.7.0 (breaking)
- Move runnerctl into a src/runnerctl package (breaking)
- Split instance validation into one check per concern
- Split registration parsing and reconcile into named stages
- Document every public symbol and gate it in ruff

### Documentation

- Rewrite the README and add agent rules from the repo-docs template

Earlier history is in `git log`.
