# NixOS module options

`just docs` writes this file from `nix/module.nix`. Do not edit it.
Each option is below `services.gitlab-runnerctl`.

| Option | Type | Default | Meaning |
| --- | --- | --- | --- |
| `enable` | boolean | `false` | Whether to enable GitLab Runner instances, each with its own account and its own rootless Podman. |
| `instances` | attribute set of (submodule) | `{ }` | The Runner instances. Each name gives the account `gitlab-runner-<name>`. |
| `instances.<name>.settings` | TOML value | `{ }` | Instance keys, as in an instance file. They override the template and the shared settings. |
| `instances.<name>.template` | null or one of "dotnet", "frontend", "fullstack" | `null` | The Runner template that this instance starts from. |
| `package` | package | `gitlab-runnerctl.packages.${system}.runnerctl` | The runnerctl package. |
| `settings` | TOML value | `{ }` | Keys that every instance shares, such as `provider`, `gitlab` and `network`. |
