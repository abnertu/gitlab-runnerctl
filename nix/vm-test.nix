# Switch a NixOS VM between generations while its Runners run real jobs.
# The VM has no network: a local registry holds the images, and synthetic-gitlab.py gives out the jobs.
{ self, pkgs }:
let
  inherit (pkgs) lib;

  # The image references that runnerctl pins, so that a new pin needs no change here.
  pinned =
    name:
    builtins.head (
      lib.concatMap (
        line:
        let
          match = builtins.match "${name} = \"docker.io/(.*)\"" line;
        in
        lib.optionals (match != null) match
      ) (lib.splitString "\n" (builtins.readFile ../src/runnerctl/config.py))
    );

  certificate =
    pkgs.runCommand "synthetic-gitlab-certificate" { nativeBuildInputs = [ pkgs.openssl ]; }
      ''
        mkdir "$out"
        openssl req -x509 -newkey rsa:2048 -nodes -keyout "$out/key" -out "$out/crt" -days 3650 \
          -subj /CN=localhost -addext subjectAltName=DNS:localhost
        cat ${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt "$out/crt" > "$out/bundle"
      '';

  image =
    name: contents: config:
    pkgs.dockerTools.buildLayeredImage {
      inherit name config;
      tag = "vm-test";
      contents = contents ++ [
        pkgs.bashInteractive
        pkgs.coreutils
        pkgs.dockerTools.binSh
        pkgs.findutils
        pkgs.gnugrep
        pkgs.gnused
      ];
      extraCommands = ''
        mkdir -p etc/ssl/certs home/gitlab-runner root tmp
        chmod 1777 tmp
        printf '%s\n' root:x:0:0::/root:/bin/sh gitlab-runner:x:999:999::/home/gitlab-runner:/bin/sh > etc/passwd
        printf '%s\n' root:x:0: gitlab-runner:x:999: > etc/group
        cp ${certificate}/bundle etc/ssl/certs/ca-certificates.crt
      '';
    };

  # GitLab Runner starts both of these names in its helper image.
  helper = pkgs.runCommand "gitlab-runner-helper" { } ''
    mkdir -p "$out/bin"
    ln -s ${lib.getExe pkgs.gitlab-runner} "$out/bin/gitlab-runner-helper"
    ln -s ${lib.getExe pkgs.bashInteractive} "$out/bin/gitlab-runner-build"
  '';

  images = {
    ${pinned "MANAGER_IMAGE"} = image "manager" [ ] {
      Entrypoint = [ (lib.getExe pkgs.gitlab-runner) ];
    };
    ${pinned "VALIDATION_IMAGE"} = image "validation" [ pkgs.curl ] { };
    "gitlab-org/gitlab-runner/gitlab-runner-helper:x86_64-v${pkgs.gitlab-runner.version}" =
      image "helper" [ helper pkgs.gitMinimal ]
        { };
    "library/job:1" = image "job" [ ] { };
  };

  registry = "127.0.0.1:5000";
in
pkgs.testers.runNixOSTest {
  name = "gitlab-runnerctl-withdrawal";

  nodes.machine = {
    imports = [ self.nixosModules.default ];

    networking.useDHCP = false;
    security.pki.certificateFiles = [ "${certificate}/crt" ];

    virtualisation = {
      cores = 2;
      diskSize = 8192;
      memorySize = 3072;
    };

    environment.etc."containers/registries.conf".source = lib.mkForce (
      (pkgs.formats.toml { }).generate "registries.conf" {
        registry =
          map
            (prefix: {
              inherit prefix;
              location = registry;
              insecure = true;
            })
            [
              "docker.io"
              "registry.gitlab.com"
            ];
      }
    );

    services.dockerRegistry.enable = true;

    systemd.services.synthetic-gitlab = {
      wantedBy = [ "multi-user.target" ];
      before = [ "gitlab-runnerctl.service" ];
      serviceConfig.ExecStart = "${lib.getExe pkgs.python3} ${./synthetic-gitlab.py} ${certificate}/crt ${certificate}/key /var/log/jobs";
    };

    services.gitlab-runnerctl = {
      enable = true;

      settings = {
        provider = "gitlab";
        gitlab = {
          url = "https://localhost:8443";
          health_url = "https://localhost:8443/health";
        };
        runner = {
          name = lib.mkDefault "declared";
          cpus = "1";
          memory = "256m";
          shm_size_bytes = 67108864;
          default_job_image = "docker.io/library/job:1";
          allowed_images = [ "docker.io/library/job:*" ];
        };
      };

      instances = lib.genAttrs [ "frontend" "dotnet" ] (_: { });
    };

    specialisation = {
      changed.configuration.services.gitlab-runnerctl.settings.runner.name = "changed";
      upgraded.configuration.services.gitlab-runnerctl.package =
        self.packages.${pkgs.stdenv.hostPlatform.system}.runnerctl.overrideAttrs
          { pname = "gitlab-runnerctl-upgraded"; };
      dropped.configuration.services.gitlab-runnerctl.instances = lib.mkForce { frontend = { }; };
      # The module then sets nothing, as in a configuration that does not import it.
      disabled.configuration.services.gitlab-runnerctl.enable = lib.mkForce false;
    };
  };

  testScript = ''
    import json
    import time

    IMAGES = json.loads("""${builtins.toJSON images}""")
    MANAGED = "--filter label=com.gitlab.gitlab-runner.managed=true"
    NAMES = ("frontend", "dotnet")


    def account(name: str, command: str) -> str:
        """`command` as the Runner account `name`."""
        user = f"gitlab-runner-{name}"
        runtime = f"/run/user/$(id -u {user})"

        return (
            f"setpriv --reuid {user} --regid {user} --init-groups env --chdir=/ HOME=/home/{user}"
            f" PATH=/run/wrappers/bin:$PATH XDG_RUNTIME_DIR={runtime}"
            f" DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus {command}"
        )


    def containers(name: str, options: str) -> list[str]:
        return machine.succeed(account(name, f"podman ps --quiet {options}")).split()


    def wait_for_job(name: str) -> str:
        """Wait for the build container of a new job; return its ID."""
        # Without the bus of the user, the first Podman command leaves its pause process in the
        # shell of the test, where no withdrawal ends it. An active unit proves that the bus is up.
        unit = f"systemctl --user --quiet is-active gitlab-runner-{name}.service"
        machine.wait_until_succeeds(account(name, unit), timeout=180)
        build = f"podman ps --quiet {MANAGED} --filter name=-build$"
        machine.wait_until_succeeds(f"test -n \"$({account(name, build)})\"", timeout=180)

        return containers(name, f"{MANAGED} --filter name=-build$")[0]


    def add_dependent(name: str, build: str) -> str:
        """Add a container that uses the network of `build`, as a build uses its service."""
        image = machine.succeed(
            account(name, f"podman inspect --format '{{{{.Image}}}}' {build}")
        ).strip()
        options = (
            "--detach --pull=never --label com.gitlab.gitlab-runner.managed=true"
            f" --network container:{build} --entrypoint sleep"
        )

        return machine.succeed(account(name, f"podman run {options} {image} 600")).strip()


    def user_manager(name: str) -> str:
        """The start of the user manager. A withdrawal ends it, also when the Runner comes back."""
        uid = machine.succeed(f"id -u gitlab-runner-{name}").strip()

        return machine.succeed(f"systemctl show --property=InvocationID user@{uid}.service")


    def switch(generation: str) -> int:
        """Switch as `nixos-rebuild test` does; return the exit status."""
        path = "" if generation == "base" else f"/specialisation/{generation}"
        started = time.monotonic()
        status, output = machine.execute(
            f"/run/base{path}/bin/switch-to-configuration test 2>&1", timeout=600
        )
        print(f"switch to {generation}: status {status}, {time.monotonic() - started:.0f} s\n{output}")

        return status


    def assert_withdrawn(name: str) -> None:
        uid = UIDS[name]
        machine.fail(f"getent passwd gitlab-runner-{name}")
        # pgrep exits with status 1 when no process matches.
        status, processes = machine.execute(f"pgrep --list-full --uid {uid}")
        assert status == 1, f"processes of {name} remain: {processes}"
        machine.fail(f"test -e /run/user/{uid}")
        machine.fail(f"test -e /var/lib/systemd/linger/gitlab-runner-{name}")


    def sub_ids() -> str:
        return machine.succeed("sort /etc/subuid /etc/subgid")


    machine.wait_for_unit("multi-user.target")
    machine.wait_for_unit("docker-registry.service")
    machine.succeed("ln -sfn $(readlink -f /run/current-system) /run/base")
    UIDS = {name: machine.succeed(f"id -u gitlab-runner-{name}").strip() for name in NAMES}

    with subtest("Deploy two instances, each with a running job"):
        for reference, archive in IMAGES.items():
            machine.succeed(
                "${lib.getExe pkgs.skopeo} --insecure-policy copy --dest-tls-verify=false"
                f" docker-archive:{archive} docker://${registry}/{reference}"
            )

        # The first run writes config.toml. The entry below stands for `runnerctl register`.
        machine.succeed("systemctl restart gitlab-runnerctl.service")
        for name in NAMES:
            entry = (
                '[[runners]]\nname = "x"\nurl = "https://localhost:8443"\nid = 1\n'
                f'token = "synthetic-{name}"\nexecutor = "docker"\n[runners.docker]\nimage = "x"\n'
            )
            config = f"/home/gitlab-runner-{name}/gitlab-runner/config/config.toml"
            machine.succeed(f"cat >> {config} <<'EOF'\n{entry}EOF")

        machine.succeed("systemctl restart gitlab-runnerctl.service")
        for name in NAMES:
            wait_for_job(name)

    with subtest("A changed declaration and an upgrade withdraw nothing"):
        managers = {name: user_manager(name) for name in NAMES}
        for generation in ("changed", "upgraded", "base"):
            assert switch(generation) == 0
            for name in NAMES:
                assert user_manager(name) == managers[name], (generation, name)
                wait_for_job(name)
                # A restart of the manager leaves no container of its old job.
                assert len(containers(name, f"{MANAGED} --filter name=-build$")) == 1

    with subtest("A manager that crashed leaves no container of its job"):
        old = wait_for_job("frontend")
        add_dependent("frontend", old)
        machine.succeed(account("frontend", "podman kill gitlab-runner-frontend"))
        gone = f"podman ps --all --quiet --filter id={old}"
        machine.wait_until_succeeds(f"test -z \"$({account('frontend', gone)})\"", timeout=120)
        wait_for_job("frontend")

    with subtest("A dropped instance ends with its job, and the other one runs on"):
        ended = wait_for_job("dotnet")
        add_dependent("dotnet", ended)
        kept = wait_for_job("frontend")
        ranges = sub_ids()
        machine.succeed("truncate --size 0 /var/log/jobs")
        assert switch("dropped") == 0
        assert_withdrawn("dotnet")
        assert kept in containers("frontend", "")
        # Podman moves itself to a scope of the user, so its lines do not belong to the unit.
        journal = machine.succeed("journalctl --identifier gitlab-runnerctl-withdraw")
        assert ended in journal, "the withdrawal did not remove the job container"
        assert "did not complete" not in journal
        machine.succeed("grep --quiet 'failed runner_system_failure' /var/log/jobs")

    with subtest("A returned instance takes a job with its old identity"):
        assert switch("base") == 0
        assert machine.succeed("id -u gitlab-runner-dotnet").strip() == UIDS["dotnet"]
        assert sub_ids() == ranges
        wait_for_job("dotnet")
        # The containers of the new job, and none of the old one.
        label = '{{index .Labels "com.gitlab.gitlab-runner.job.id"}}'
        jobs = machine.succeed(account("dotnet", f"podman ps --all {MANAGED} --format '{label}'"))
        assert len(set(jobs.split())) == 1, jobs

    with subtest("An instance returns whose unit was restarted, or stopped before a switch"):
        machine.succeed("systemctl restart gitlab-runnerctl-instance-frontend.service")
        wait_for_job("frontend")
        machine.succeed("systemctl stop gitlab-runnerctl-instance-frontend.service")
        machine.fail(f"pgrep --uid {UIDS['frontend']}")
        assert switch("base") == 0
        wait_for_job("frontend")

    with subtest("A failed step does not keep a dropped instance alive"):
        wait_for_job("dotnet")
        # Without these sockets, no user unit can be stopped. The Podman that hangs comes first in PATH.
        machine.succeed("rm /run/user/{0}/bus /run/user/{0}/systemd/private".format(UIDS["dotnet"]))
        podman = "/run/wrappers/bin/podman"
        machine.succeed(f"printf '#!/bin/sh\nexec sleep 600\n' > {podman} && chmod +x {podman}")
        # switch-to-configuration does not report a unit that fails while it stops.
        assert switch("dropped") == 0
        unit = "gitlab-runnerctl-instance-dotnet.service"
        machine.succeed(f"journalctl --unit {unit} --grep 'the withdrawal did not complete'")
        assert_withdrawn("dotnet")
        machine.succeed(f"rm --force {podman}")
        assert switch("base") == 0
        wait_for_job("dotnet")

    with subtest("An instance can go after its removal"):
        machine.succeed("runnerctl remove dotnet --yes --keep-gitlab")
        assert switch("dropped") == 0
        assert_withdrawn("dotnet")
        assert switch("base") == 0

    with subtest("Both instances end when the module goes"):
        wait_for_job("frontend")
        assert switch("disabled") == 0
        for name in NAMES:
            assert_withdrawn(name)

        assert switch("base") == 0

    with subtest("A reboot withdraws nothing"):
        old = wait_for_job("frontend")
        machine.shutdown()
        machine.start()
        machine.wait_for_unit("gitlab-runnerctl.service")
        wait_for_job("frontend")
        assert old not in containers("frontend", "--all")
        # The user manager stops at the same time, so the state of the Runner can hide a withdrawal.
        unit = "gitlab-runnerctl-instance-frontend.service"
        machine.succeed(f"journalctl --boot=-1 --unit {unit} --grep 'keep the Runner'")
        machine.succeed("systemctl is-active gitlab-runnerctl-instance-frontend.service")
  '';
}
