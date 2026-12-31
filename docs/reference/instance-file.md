# Instance file keys

`just docs` writes this file from `src/runnerctl/config.py`. Do not edit it.

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `extends` | string | no | no base | The base file, relative to the instance file. A base cannot extend another file. |
| `provider` | string | yes | | The CI provider: `gitlab`. |
| `uid` | integer | on `arch` | the UID that the host gave the account | The UID of the instance account. It is positive, and no two instances share it. Declare it together with `subordinate_id_start`. |
| `subordinate_id_start` | integer | on `arch` | the ranges in `/etc/subuid` and `/etc/subgid` | The first subordinate UID and GID. Each instance gets 65536 IDs. The ranges of two instances cannot overlap. |
| `gitlab.url` | string | yes | | The HTTPS URL of GitLab. |
| `gitlab.health_url` | string | yes | | An HTTPS URL on the hostname of `gitlab.url`, for the health probe. |
| `gitlab.ca_certificate` | string | no | no CA | An existing CA file with the suffix `.crt` or `.pem`. The path is relative to the file that declares it. The `nixos` platform rejects the key. |
| `runner.name` | string | yes | | The name of the runner in its configuration. |
| `runner.cpus` | string | yes | | The CPU limit of a job container: a plain decimal from 0.01 to 1000, such as `"0.5"`. `"1e0"` and `".5"` are invalid. |
| `runner.memory` | string | yes | | The memory limit of a job container: a positive integer with an optional unit `k`, `m`, `g` or `t`, such as `"4g"`. |
| `runner.service_cpus` | string | no | no limit | The CPU limit of each service container, in the format of `runner.cpus`. |
| `runner.service_memory` | string | no | no limit | The memory limit of each service container, in the format of `runner.memory`. |
| `runner.shm_size_bytes` | integer | yes | | The size of `/dev/shm` in a job container, in bytes. It is positive. |
| `runner.default_job_image` | string | yes | | The image of a job that names none. It has a registry and a tag or digest. The tag `latest` is invalid. The image matches a pattern of `runner.allowed_images`. |
| `runner.allowed_images` | array of strings | yes | | The patterns of the images that a job can use, with at least one pattern. Each pattern has a registry and a tag or digest, and can use the wildcards `*` and `?`. The tag `latest` is invalid. |
| `runner.allowed_services` | array of strings | no | `[]` | The patterns of the service images that a job can use, in the format of `runner.allowed_images`. With an empty list, a job that names a service fails. |
| `network.required_interface` | string | no | no check | A network interface that must be up before reconciliation. |
| `network.dns` | string | no | no override | The IP address of the DNS server for job containers. |
