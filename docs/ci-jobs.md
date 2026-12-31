# CI jobs

These patterns are for jobs on a runner from the [`fullstack` template](../templates/fullstack.toml).
Each job runs as root in a rootless Podman container, without privileges and without a Podman socket.
A runner runs one job at a time.

## Select the runner

Give each job the tags of the runner registration in GitLab.
The `i3s` runner of `i3s-framework` has the tags `podman`, `dotnet` and `frontend`:

```yaml
default:
  tags: [podman, dotnet, frontend]
```

Register the runner with "Run untagged jobs" off, so that it takes only tagged jobs.

## Install Node.js and pnpm

The .NET SDK image has no Node.js.
Install Node.js and pnpm from pinned release tarballs.
Check the checksum of each tarball.
Do not use corepack. pnpm recommends its standalone release for CI.

```yaml
.toolchain: &toolchain
  - if ! command -v curl >/dev/null || ! command -v git >/dev/null; then apt-get update -qq && apt-get install -y -qq curl git ca-certificates; fi
  - curl -fsSLo /tmp/node.tar.gz https://nodejs.org/dist/v24.24.0/node-v24.24.0-linux-x64.tar.gz
  - echo "dde10a3a9dc4b3a942ecd0aef322dd9ed3ad869eebe7988cfba8101efd6ea937  /tmp/node.tar.gz" | sha256sum -c -
  - tar -xzf /tmp/node.tar.gz -C /usr/local --strip-components=1
  - curl -fsSLo /tmp/pnpm.tar.gz https://github.com/pnpm/pnpm/releases/download/v12.10.1/pnpm-linux-x64.tar.gz
  - echo "502a275984a4cd01e5579ac72049a241091cac5118e44becf84951130c3e079e  /tmp/pnpm.tar.gz" | sha256sum -c -
  - mkdir -p /opt/pnpm && tar -xzf /tmp/pnpm.tar.gz -C /opt/pnpm
  - ln -sf /opt/pnpm/pnpm /usr/local/bin/pnpm

test_tools:
  image: mcr.microsoft.com/dotnet/sdk:10.0.405-noble
  before_script: *toolchain
  script:
    - pnpm install --frozen-lockfile
    - pnpm test
```

Install the pinned Node.js in the Playwright image too, because that image does not pin its Node.js version.

## Run browser tests

Use `mcr.microsoft.com/playwright` with the tag of the `@playwright/test` version in the lockfile, such as `v1.64.0-noble`.
The image holds the browsers of that version. Do not run `playwright install`.
The template raises `runner.shm_size_bytes` for Chromium.

## Use services

The template allows PostgreSQL and Redis from `docker.io/library`. Pin each service by digest:

```yaml
test_core:
  services:
    - name: docker.io/library/postgres@sha256:4cc13dede823cab4e05290c7fb3350fb4e599ecabd9b07e6706b5d5e8f5bc929
      alias: postgres
      variables:
        POSTGRES_USER: i3s_verify
        POSTGRES_PASSWORD: i3s-verify-only
    - name: docker.io/library/redis@sha256:3cec5b939d7b6a96e3850ba39e841c6304a0f948c1824c720b8e7d4bb94738e5
      alias: redis
      command: ["redis-server", "--requirepass", "i3s-verify-only"]
```

- The template limits the CPU and the memory of each service.
- A service starts before the job script, so it cannot read files of the job. Give it fixed values that serve only the test.
- Reach a service by its alias, such as `postgres:5432`.
- Another service image fails the job. A runner from the `frontend` or `dotnet` template rejects each service.

## Bridge a service to loopback

Some fixtures accept only a loopback address. Forward a loopback port to the service with Node.js:

```js
// forward.mjs: node forward.mjs <local port>:<host>:<port> ...
import net from "node:net";

for (const spec of process.argv.slice(2)) {
  const [local, host, port] = spec.split(":");
  net
    .createServer((client) => {
      const upstream = net.connect(Number(port), host);
      client.pipe(upstream).pipe(client);
      client.on("error", () => upstream.destroy());
      upstream.on("error", () => client.destroy());
    })
    .listen(Number(local), "127.0.0.1");
}
```

```yaml
  script:
    - node forward.mjs 55432:postgres:5432 56379:redis:6379 &
```

## Cache packages

Keep the package stores in the project directory.
Cache the stores by lockfile.
Set the pnpm store in the job script, after the toolchain installs pnpm:

```yaml
variables:
  NUGET_PACKAGES: $CI_PROJECT_DIR/.nuget/packages

test_tools:
  cache:
    key:
      files: [pnpm-lock.yaml]
    paths: [.pnpm-store, .nuget/packages]
  before_script: *toolchain
  script:
    - pnpm config set store-dir "$CI_PROJECT_DIR/.pnpm-store"
    - pnpm install --frozen-lockfile
    - pnpm test
```

The cache stays on the runner host. It is not shared with other runners.
`prune-volumes` removes the clone and the cache of a project that no job changed for the idle time.
On NixOS, a weekly timer runs it. See [Prune cache volumes](operation.md#prune-cache-volumes).

## Limits

- A job cannot build container images. The runner has no Podman socket for jobs.
- The template limits the CPU and the memory of the job container. Split a heavy suite into more jobs, or reduce its workers.
