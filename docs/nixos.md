# NixOS

On NixOS, the module `nixosModules.default` declares the instances. NixOS and runnerctl share the work:

| Owner | Items |
| --- | --- |
| NixOS | The account, its group, its home, its UID, its sub-ID ranges, linger and Podman. |
| runnerctl | The Runner configuration, the user unit, the manager image, the service and the registration. |

You declare no UID and no sub-ID range. NixOS gives each account a system UID in 400–999 and a range of 65536 sub-IDs.

## Declare the instances

Add the flake input and import the module:

```nix
# flake.nix
inputs.gitlab-runnerctl.url = "github:abnertu/gitlab-runnerctl/v0.7.0";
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

## Register

Register each new instance once. Read the token into the environment, so that it stays out of the shell history:

```bash
read -rs GITLAB_RUNNER_TOKEN && export GITLAB_RUNNER_TOKEN
sudo --preserve-env=GITLAB_RUNNER_TOKEN runnerctl register frontend
sudo runnerctl verify frontend
```

## Limits

The `nixos` platform refuses these operations before any change:

- `gitlab.ca_certificate`. Trust the CA in the NixOS configuration. An assertion rejects it at build time.
- `purge` and `remove`. Drop the instance from the NixOS configuration.

When you drop an instance, NixOS removes its account. runnerctl does not remove its home or its GitLab registration.

NixOS keeps each UID in `/var/lib/nixos/uid-map`. Keep that directory with `/home` in your backups.
If an account gets a new UID, its home has a foreign owner, and `reconcile` stops.
