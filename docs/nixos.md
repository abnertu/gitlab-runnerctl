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
inputs.gitlab-runnerctl.url = "github:abnertu/gitlab-runnerctl/v0.10.0";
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
- `purge`. A switch or a boot starts a declared instance again. To remove an instance, see [Remove an instance](#remove-an-instance).

NixOS keeps each UID in `/var/lib/nixos/uid-map`. Keep that directory with `/home` in your backups.
If an account gets a new UID, its home has a foreign owner, and `reconcile` stops.
