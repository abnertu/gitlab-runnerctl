# Configuration

## Instance files

Write one TOML file for each instance, and name it after the environment that it serves.
`frontend.toml` declares the `frontend` instance, which runs as the account `gitlab-runner-frontend`.
An instance name starts with a lowercase letter. It holds lowercase letters, digits and hyphens, and at most 18 characters.

Put shared settings in a base file. Each instance names its base with `extends`, relative to the instance file.
A base cannot extend another file.
A key in the instance file replaces the same key of the base. Tables merge key by key.

```toml
# common.toml
provider = "gitlab"

[gitlab]
url = "https://gitlab.example"
health_url = "https://gitlab.example/users/sign_in"
# ca_certificate = "ca.crt"   # relative to the file that declares it

[network]
required_interface = "tailscale0"   # optional
dns = "100.100.100.100"             # optional
```

```toml
# frontend.toml
extends = "common.toml"
uid = 1001
subordinate_id_start = 165536

[runner]
name = "A-frontend-podman"
cpus = "3"
memory = "4g"
shm_size_bytes = 1073741824
default_job_image = "docker.io/library/node:22.22.0-bookworm"
allowed_images = ["docker.io/library/node:*"]
allowed_services = []
```

`tests/fixtures/` holds a complete example.

## Keys

| Key | Required | Meaning |
| --- | --- | --- |
| `extends` | no | The base file, relative to the instance file. |
| `provider` | yes | The CI provider. Only `gitlab` is supported. |
| `uid` | on Arch | The UID of the instance account. |
| `subordinate_id_start` | on Arch | The first subordinate UID and GID. Each instance gets 65536 IDs. |
| `gitlab.url` | yes | The HTTPS URL of GitLab. |
| `gitlab.health_url` | yes | An HTTPS URL on the same hostname, for the health probe. |
| `gitlab.ca_certificate` | no | A `.crt` or `.pem` CA file, relative to the file that declares it. |
| `runner.name` | yes | The name of the runner in its configuration. |
| `runner.cpus` | yes | The CPU limit of a job container, as a decimal string from `0.01` to `1000`, such as `"0.5"`. |
| `runner.memory` | yes | The memory limit of a job container, such as `4g`. |
| `runner.service_cpus` | no | The CPU limit of each service container, in the format of `runner.cpus`. The default is no limit. |
| `runner.service_memory` | no | The memory limit of each service container, such as `512m`. The default is no limit. |
| `runner.shm_size_bytes` | yes | The size of `/dev/shm` in a job container, in bytes. |
| `runner.default_job_image` | yes | The image of a job that names none. |
| `runner.allowed_images` | yes | The patterns of the images that a job can use. |
| `runner.allowed_services` | no | The patterns of the service images that a job can use. The default is none. |
| `network.required_interface` | no | A network interface that must be up before reconciliation. |
| `network.dns` | no | The IP address of the DNS server for job containers. |

Declare `uid` and `subordinate_id_start` together, or omit both.
On NixOS, omit both. runnerctl then reads the UID from passwd and the range from `/etc/subuid` and `/etc/subgid`.
On Arch, a command other than `validate` rejects an instance without them.

runnerctl derives these values. A declaration cannot change them:

- The account `gitlab-runner-<instance>` with the home `/home/gitlab-runner-<instance>`.
- The user unit `gitlab-runner-<instance>.service`.
- `concurrent = 1`, so each instance runs one job at a time.
- The pinned manager image and the pull policy `if-not-present`.
- `services_limit = 0` when `allowed_services` is empty, so a job that names a service fails.
  GitLab Runner allows every service image when its allowlist is empty.

## Templates

`templates/` holds one template for each known kind of runner:

| Template | Images | Services | Job | Each service |
| --- | --- | --- | --- | --- |
| `frontend.toml` | Node.js, Playwright and curl | none | 3 CPUs, 4g | |
| `dotnet.toml` | .NET SDK, runtime and ASP.NET | none | 3 CPUs, 3g | |
| `fullstack.toml` | .NET SDK, Playwright, Playwright for .NET and Node.js | PostgreSQL and Redis, by tag or digest | 3 CPUs, 3g | 1 CPU, 512m |

Each template sets `/dev/shm` to 1 GiB. The header of each template lists the image patterns.
[CI jobs](ci-jobs.md) shows the job patterns for `fullstack`.

A template holds only the `[runner]` table.
On NixOS, name the template in the module. See [NixOS](nixos.md).
On Arch, copy a template into an instance file. Then add `extends`, `uid` and `subordinate_id_start`.

## Validation

`runnerctl -c frontend.toml -c dotnet.toml validate` checks the declarations before any host change.
It reads only the instance files, the base files and the CA files. It rejects these conditions:

- an unknown key, a wrong type or a missing required key;
- two files with the same name, or a file without the `.toml` suffix;
- a UID that two instances declare;
- subordinate ID ranges that overlap;
- only one of `uid` and `subordinate_id_start`;
- GitLab URLs without HTTPS, or on different hostnames;
- an image without a registry and a tag or digest, or with the tag `latest`;
- a default job image that matches no pattern of `allowed_images`;
- a CPU limit that is not a plain decimal from 0.01 to 1000, such as `1e0`, `.5` or `0.001`;
- a memory limit that is not a positive size;
- a CA file that is missing or has another suffix.

Each other command validates the whole set first. So pass every instance file on each call.
