# NixOS

On NixOS, the module `nixosModules.default` declares the instances. NixOS and runnerctl share the work:

| Owner | Items |
| --- | --- |
| NixOS | The account, its group, its UID, its sub-ID ranges, linger and Podman. NixOS creates the home. |
| runnerctl | The Runner configuration, the user unit, the manager image, the service and the registration. `remove` deletes the home. |

You declare no UID and no sub-ID range. NixOS gives each account a system UID in 400–999 and a range of 65536 sub-IDs.

## Declare the instances

Add the flake input and import the module:

```nix
# flake.nix
inputs.gitlab-runnerctl.url = "github:abnertu/gitlab-runnerctl/v0.11.0";
```

```nix
# configuration.nix
{ inputs, ... }:
{
  imports = [ inputs.gitlab-runnerctl.nixosModules.default ];

  services.gitlab-runnerctl = {
    enable = true;

    settings = {
      provider = "gitlab";
      gitlab = {
        url = "https://gitlab.example";
        health_url = "https://gitlab.example/users/sign_in";
      };
    };

    instances.frontend.template = "frontend";

    instances.dotnet = {
      template = "dotnet";
      settings.runner.memory = "8g";
    };
  };
}
```

| Option | Meaning |
| --- | --- |
| `enable` | Declare the instances, their accounts and Podman. |
| `package` | The runnerctl package. The default is the package of this flake. |
| `settings` | Keys that every instance shares, such as `provider`, `gitlab` and `network`. |
| `instances.<name>.template` | A template from `templates/`: `frontend`, `dotnet` or `fullstack`. The default is none. |
| `instances.<name>.settings` | Instance keys, as in an instance file. |

An instance key replaces the template key, and a template key replaces the shared key. Tables merge key by key.
[Configuration](configuration.md) describes each key. Do not set `uid` or `subordinate_id_start`. An assertion rejects them.
Do not set `extends`. Put the shared keys in `settings`. An assertion rejects `extends`.

The module writes each instance to `/etc/gitlab-runnerctl/<name>.toml`.
Its `runnerctl` command passes all of these files, unless you give `-c` or `--config`.
The build runs `runnerctl validate` on all instance files. An invalid instance stops the build before a new generation exists.

## Switch

`nixos-rebuild switch` starts the unit `gitlab-runnerctl.service`. The unit runs `runnerctl reconcile` for each instance in turn.

- The unit runs at each boot, after `network-online.target` and `linger-users.service`.
- A switch runs it again only when an instance file or the runnerctl package changes.
- A failed instance does not stop the next instance. The unit fails after the last instance, and the switch reports the failure.
- A failed unit runs again at the next switch.

Read the result with `journalctl -u gitlab-runnerctl`.

## Drop an instance

Drop an instance from the configuration to stop its Runner and keep its data.
Pause the runner in GitLab and wait for its jobs first. A running job is lost.
Then run `nixos-rebuild switch`. You can also drop the whole module in one switch.

Each instance has the unit `gitlab-runnerctl-instance-<name>.service`. The switch stops the unit of a dropped instance. This stop does these steps:

- It disables and stops the Runner service and the Podman socket.
- It removes the job containers, running or exited.
- It disables linger and stops the user manager, which ends each process of the account.

The home stays, with the registration, the images and the volumes. NixOS then removes the account and keeps its UID.
Declare the instance again to start it with the same UID, sub-ID ranges and registration.
To delete the data and the GitLab runner too, [remove the instance](#remove-an-instance).

Each step has a time limit. A step that fails or hangs does not stop the next step. The switch does not report the failure and exits with status 0.
Read the result with `journalctl -u gitlab-runnerctl-instance-<name>`.
Only a failed stop of the user manager can leave a process.

These limits apply:

- The generation that you switch from must have the units. Upgrade from v0.11.0 or older first. Drop the instance in a later switch.
- A switch to a generation without the units stops and starts each Runner. A rollback to v0.11.0 or older is such a switch.
- `systemctl stop` of the unit also stops the Runner. The next switch or boot starts a declared instance again. `systemctl start gitlab-runnerctl` does the same.
- `systemctl isolate` to a target without the unit also stops the Runner. It starts again with `multi-user.target`.
- A shutdown does not withdraw an instance.
- With `services.userborn`, `nixos-rebuild boot` does not withdraw an instance: its Runner starts at the next boot. Use `nixos-rebuild switch` to drop it.
- With `services.userborn`, a new account gets no sub-ID range, so `reconcile` stops. `systemd.sysusers` is not tested.

## Prune images and cache volumes

The timer `gitlab-runnerctl-prune.timer` starts `gitlab-runnerctl-prune.service` once a week.
For each instance in turn, the service runs `runnerctl prune-images` and then `runnerctl prune-volumes`.
[Prune images](operation.md#prune-images) and [Prune cache volumes](operation.md#prune-cache-volumes) describe what each command removes.

- The timer adds a random delay of up to 1 hour.
- After a missed run, the timer starts the service at the next boot.
- The service starts after `gitlab-runnerctl.service`.
- `gitlab-runnerctl.service` waits while a prune runs, so a switch does not fail on the lock.
- A failed command does not stop the next command. The service fails after the last instance.

Read the result with `journalctl -u gitlab-runnerctl-prune`.
A manual runnerctl operation during the weekly run makes the service fail on the lock. The next run prunes.

Before v0.10.0, the units were `gitlab-runnerctl-prune-images.service` and `gitlab-runnerctl-prune-images.timer`.
Rename each reference to them in your NixOS configuration.

## Register

Register each new instance once. Read the token into the environment, so that it stays out of the shell history:

```bash
read -rs GITLAB_RUNNER_TOKEN && export GITLAB_RUNNER_TOKEN
sudo --preserve-env=GITLAB_RUNNER_TOKEN runnerctl register frontend
sudo runnerctl verify frontend
```

## Remove an instance

`remove` deletes the data of an instance and its runner in GitLab.
Remove an instance before you drop its declaration:

```bash
sudo runnerctl remove frontend
sudo runnerctl remove frontend --yes
```

1. Run `remove`. The first command shows the preview. The second command removes the instance.
2. Drop the instance from the NixOS configuration.
3. Run `nixos-rebuild switch`.

`remove` stops the user manager and kills every process of the UID and its sub-UID range.
Then it deletes the GitLab runner, `config.toml` and the home.
It keeps the account, its group, its sub-ID ranges and linger. NixOS deletes them at the switch.

A switch before the drop creates the home again.
A boot, or a switch that runs `gitlab-runnerctl.service`, also starts the instance again.
In both cases, run `remove` again.

If you dropped the declaration first, add it back.
Then run `nixos-rebuild switch`.
Then remove the instance.

## Limits

The `nixos` platform refuses these operations before any change:

- `gitlab.ca_certificate`. Trust the CA in the NixOS configuration. An assertion rejects it at build time.
- `purge`. A switch or a boot starts a declared instance again. [Drop the instance](#drop-an-instance) or [remove it](#remove-an-instance).

NixOS keeps each UID in `/var/lib/nixos/uid-map`. Keep that directory with `/home` in your backups.
If an account gets a new UID, its home has a foreign owner, and `reconcile` stops.
