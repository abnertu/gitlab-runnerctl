# Configuration

## Instance files

Write one TOML file for each instance, and name it after the environment that it serves.
`frontend.toml` declares the `frontend` instance, which runs as the account `gitlab-runner-frontend`.
[Commands](reference/commands.md) gives the rule for an instance name, at `--config`.

Put shared settings in a base file. Each instance names its base with `extends`.
A key in the instance file replaces the same key of the base. Tables merge key by key.

The [README](../README.md#usage) shows a base file and an instance file. `tests/fixtures/` holds a complete set.

## Keys

[Instance file keys](reference/instance-file.md) lists each key with its type, default and limits.

On NixOS, omit `uid` and `subordinate_id_start`. runnerctl then reads both from the host.
On Arch, only `validate` accepts an instance without them.

runnerctl sets these values itself. No key changes them:

- The account `gitlab-runner-<instance>` with the home `/home/gitlab-runner-<instance>`.
- The user unit `gitlab-runner-<instance>.service`.
- `concurrent = 1`, so each instance runs one job at a time.
- The pinned manager image and the pull policy `if-not-present`.
- `services_limit = 0` when `allowed_services` is empty, because GitLab Runner then allows every service image.

## Templates

[`templates/`](../templates) holds one template for each known kind of runner. The first line of each file names its jobs.
[CI jobs](ci-jobs.md) shows the job patterns for `fullstack`.

A template holds only the `[runner]` table.
On NixOS, name the template in the module. See [NixOS](nixos.md).
On Arch, copy a template into an instance file. Then add `extends`, `uid` and `subordinate_id_start`.

## Validation

`validate` checks the declarations and changes nothing on the host:

```bash
runnerctl -c frontend.toml -c dotnet.toml validate
```

It rejects an unknown key, so a typo never falls back to a default.
It also rejects a value outside the [limits of its key](reference/instance-file.md).

Each other command validates the whole set first. So pass every instance file on each call.
