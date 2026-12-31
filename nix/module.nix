# NixOS module: NixOS owns the Runner accounts, their sub-IDs, linger and Podman.
# runnerctl owns the Runner config, the user unit, the image and the service.
{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  inherit (lib)
    mapAttrs'
    mkEnableOption
    mkIf
    mkOption
    nameValuePair
    types
    ;

  cfg = config.services.gitlab-runnerctl;
  toml = pkgs.formats.toml { };

  templates = {
    dotnet = ../templates/dotnet.toml;
    frontend = ../templates/frontend.toml;
    fullstack = ../templates/fullstack.toml;
  };

  account = name: "gitlab-runner-${name}";

  template =
    instance:
    lib.optionalAttrs (instance.template != null) (
      builtins.fromTOML (builtins.readFile templates.${instance.template})
    );

  # The keys of the template and the instance, without the shared settings.
  own = instance: lib.recursiveUpdate (template instance) instance.settings;

  # Shared settings, then the template, then the instance: the most specific value wins.
  merged =
    instance:
    lib.foldl' lib.recursiveUpdate { } [
      cfg.settings
      (template instance)
      instance.settings
    ];

  instanceFiles = lib.mapAttrs (
    name: instance: toml.generate "${name}.toml" (merged instance)
  ) cfg.instances;

  # A cross build cannot run the host package, so it validates with the build platform's runnerctl.
  validator =
    if lib.systems.equals pkgs.stdenv.buildPlatform pkgs.stdenv.hostPlatform then
      cfg.package
    else
      self.packages.${pkgs.stdenv.buildPlatform.system}.runnerctl;

  # The only source of the /etc files: an invalid instance set fails the build.
  # runnerctl names an instance after its file, so each file is copied to <name>.toml.
  validated = pkgs.runCommand "gitlab-runnerctl-instances" { } ''
    mkdir "$out"
    ${lib.concatStrings (
      lib.mapAttrsToList (name: file: ''
        cp ${file} "$out"/${lib.escapeShellArg "${name}.toml"}
      '') instanceFiles
    )}
    cd "$out"
    ${lib.getExe' validator "runnerctl"} --platform nixos ${
      lib.concatMapStringsSep " " (name: "-c ${lib.escapeShellArg "${name}.toml"}") (
        lib.attrNames cfg.instances
      )
    } validate
  '';

  configArguments = lib.concatMapStringsSep " " (name: "-c /etc/gitlab-runnerctl/${name}.toml") (
    lib.attrNames cfg.instances
  );

  # Pass every declared instance, unless the caller names its own files.
  # argparse also accepts the abbreviations of --config, such as --conf.
  runnerctl = pkgs.writeShellApplication {
    name = "runnerctl";
    text = ''
      for argument in "$@"; do
        case "$argument" in
          -c* | --c*)
            exec ${lib.getExe' cfg.package "runnerctl"} "$@"
            ;;
        esac
      done

      exec ${lib.getExe' cfg.package "runnerctl"} ${configArguments} "$@"
    '';
  };

  systemctl = lib.getExe' config.systemd.package "systemctl";
  pruneUnit = "gitlab-runnerctl-prune.service";

  # Run the commands for each instance in turn: the runnerctl lock does not wait.
  # A failed command does not stop the next one; the unit fails at the end.
  eachInstance = commands: ''
    failed=0
    for name in ${lib.escapeShellArgs (lib.attrNames cfg.instances)}; do
      ${lib.concatMapStringsSep "\n  " (
        command: "${lib.getExe runnerctl} ${command} \"$name\" || failed=1"
      ) commands}
    done

    exit "$failed"
  '';

  # A rename of this unit withdraws and restarts each Runner once on the next switch.
  instanceService = name: "gitlab-runnerctl-instance-${name}";
  instanceUnits = map (name: "${instanceService name}.service") (lib.attrNames cfg.instances);

  # Withdraw the Runner of the account $1. switch-to-configuration stops the unit of
  # a dropped instance before it removes the account, with the script of the old generation.
  withdraw = lib.getExe (
    pkgs.writeShellApplication {
      name = "gitlab-runnerctl-withdraw";
      runtimeInputs = [
        config.systemd.package
        config.virtualisation.podman.package
        pkgs.coreutils
        pkgs.util-linux
      ];
      text = ''
        user=$1
        unit=$user.service

        # The unit also stops at a shutdown, where the instance stays declared.
        # `is-system-running` exits with status 1 for a degraded system, so only its answer counts.
        state=$(systemctl is-system-running) || true
        case "$state" in
          running | degraded | starting) ;;
          *)
            echo "$user: keep the Runner, the system state is '$state'"
            exit 0
            ;;
        esac

        uid=$(id -u "$user")
        gid=$(id -g "$user")
        failed=0

        as_account() {
          setpriv --reuid "$uid" --regid "$gid" --init-groups env --chdir=/ \
            HOME="/home/$user" \
            PATH="/run/wrappers/bin:$PATH" \
            XDG_RUNTIME_DIR="/run/user/$uid" \
            DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
            "$@"
        }

        # `runnerctl remove` already ended the user manager and deleted the home.
        if systemctl --quiet is-active "user@$uid.service"; then
          # A command that hangs must leave time for the steps below, so each has a limit.
          as_account timeout --kill-after=5 60 \
            systemctl --user disable --now "$unit" podman.socket || failed=1
          # The same command and passes as remove_job_containers_command in model.py.
          remove_jobs="podman rm --force --ignore --time 10 --filter label=com.gitlab.gitlab-runner.managed=true"
          as_account timeout --kill-after=5 45 "$BASH" -c "$remove_jobs || $remove_jobs" || failed=1
        fi

        # These two steps end each process of the account, whatever failed above.
        loginctl disable-linger "$user" || failed=1
        systemctl stop "user@$uid.service" || failed=1

        # logind lists the user for about 10 seconds more. switch-to-configuration
        # fails when it reloads the units of a listed user without a runtime directory.
        for _ in $(seq 200); do
          loginctl show-user "$uid" >/dev/null 2>&1 || break
          sleep 0.1
        done

        if [ "$failed" = 1 ]; then
          echo "$user: the withdrawal did not complete" >&2
        fi

        exit "$failed"
      '';
    }
  );

  instanceModule = {
    options = {
      template = mkOption {
        type = types.nullOr (types.enum (lib.attrNames templates));
        default = null;
        description = "The Runner template that this instance starts from.";
      };

      settings = mkOption {
        inherit (toml) type;
        default = { };
        description = "Instance keys, as in an instance file. They override the template and the shared settings.";
      };
    };
  };
in
{
  options.services.gitlab-runnerctl = {
    enable = mkEnableOption "GitLab Runner instances, each with its own account and its own rootless Podman";

    package = mkOption {
      type = types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.runnerctl;
      defaultText = lib.literalExpression "gitlab-runnerctl.packages.\${system}.runnerctl";
      description = "The runnerctl package.";
    };

    settings = mkOption {
      inherit (toml) type;
      default = { };
      example = {
        provider = "gitlab";
        gitlab = {
          url = "https://gitlab.example";
          health_url = "https://gitlab.example/users/sign_in";
        };
      };
      description = "Keys that every instance shares, such as `provider`, `gitlab` and `network`.";
    };

    instances = mkOption {
      type = types.attrsOf (types.submodule instanceModule);
      default = { };
      description = "The Runner instances. Each name gives the account `gitlab-runner-<name>`.";
    };
  };

  config = mkIf cfg.enable {
    # The shared settings are checked once, even without instances; each instance checks its own keys.
    assertions =
      let
        shared = "services.gitlab-runnerctl.settings";
        inherit (cfg) settings;
      in
      [
        {
          assertion = !(settings ? uid);
          message = "${shared}: uid is allocated by NixOS; remove it.";
        }
        {
          assertion = !(settings ? subordinate_id_start);
          message = "${shared}: subordinate_id_start is allocated by NixOS; remove it.";
        }
        {
          assertion = !(settings ? gitlab.ca_certificate);
          message = "${shared}: gitlab.ca_certificate is not supported on NixOS; trust the CA in the NixOS configuration.";
        }
        {
          assertion = !(settings ? extends);
          message = "${shared}: extends is not supported; put the shared keys here directly.";
        }
      ]
      ++ lib.concatLists (
        lib.mapAttrsToList (
          name: instance:
          let
            settings = own instance;
            option = "services.gitlab-runnerctl.instances.${name}";
          in
          [
            {
              assertion = !(settings ? uid || settings ? subordinate_id_start);
              message = "${option}: NixOS allocates uid and subordinate_id_start; remove them.";
            }
            {
              assertion = !(settings ? gitlab.ca_certificate);
              message = "${option}: gitlab.ca_certificate is not supported on NixOS; trust the CA in the NixOS configuration.";
            }
            {
              assertion = !(settings ? extends);
              message = "${option}: extends is not supported; declare shared keys in services.gitlab-runnerctl.settings.";
            }
          ]
        ) cfg.instances
      );

    virtualisation.podman.enable = true;

    users.users = mapAttrs' (
      name: _:
      nameValuePair (account name) {
        isSystemUser = true;
        group = account name;
        home = "/home/${account name}";
        createHome = true;
        linger = true;
        autoSubUidGidRange = true;
      }
    ) cfg.instances;

    users.groups = mapAttrs' (name: _: nameValuePair (account name) { }) cfg.instances;

    environment.etc = {
      "gitlab-runnerctl/aardvark-dns".source =
        "${config.virtualisation.podman.package}/libexec/podman/aardvark-dns";
    }
    // mapAttrs' (
      name: _: nameValuePair "gitlab-runnerctl/${name}.toml" { source = "${validated}/${name}.toml"; }
    ) cfg.instances;

    environment.systemPackages = [ runnerctl ];

    # The unit of an instance does its work when it stops: see `withdraw`.
    systemd.services =
      mapAttrs' (
        name: _:
        nameValuePair (instanceService name) {
          description = "Withdraw the GitLab Runner instance ${name} when it is no longer declared";
          wantedBy = [ "multi-user.target" ];
          # A start of linger-users waits until a withdrawal ended.
          before = [ "linger-users.service" ];
          restartIfChanged = false;
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            ExecStart = lib.getExe' pkgs.coreutils "true";
            ExecStop = "${withdraw} ${account name}";
            # More than the limits of the steps together: 115 s for the commands of the
            # account, 120 s for the user manager and 20 s for logind.
            TimeoutStopSec = 300;
          };
        }
      ) cfg.instances
      // {
        # One unit reconciles the instances in turn: the runnerctl lock does not wait.
        gitlab-runnerctl = {
          description = "Reconcile the GitLab Runner instances";
          wantedBy = [ "multi-user.target" ];
          # A withdrawal ends linger, and only linger-users brings it back.
          wants = [
            "network-online.target"
            "linger-users.service"
          ];
          # A stop of an instance unit withdraws its Runner. The requirement stops this
          # unit too, so the next switch or start brings a declared instance back.
          requires = instanceUnits;
          after = [
            "network-online.target"
            "linger-users.service"
          ]
          ++ instanceUnits;
          restartTriggers = [ cfg.package ] ++ lib.optional (cfg.instances != { }) validated;

          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
          };

          # A running prune holds the lock, so wait for it. The wait is not an
          # ordering dependency: the prune unit is ordered after this one.
          script = ''
            while [ "$(${systemctl} show --property=ActiveState --value ${pruneUnit})" = activating ]; do
              sleep 1
            done

            ${eachInstance [ "reconcile" ]}
          '';
        };

        # Each store keeps every image that a job pulled and every cache volume of a project.
        # Prune the undeclared images and the idle cache volumes weekly.
        gitlab-runnerctl-prune = {
          description = "Prune the images and cache volumes of the GitLab Runner instances";
          # A prune that the timer catches up at boot waits for the reconcile.
          after = [ "gitlab-runnerctl.service" ];
          serviceConfig.Type = "oneshot";
          script = eachInstance [
            "prune-images"
            "prune-volumes"
          ];
        };
      };

    systemd.timers.gitlab-runnerctl-prune = {
      description = "Prune the images and cache volumes of the GitLab Runner instances weekly";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "weekly";
        Persistent = true;
        RandomizedDelaySec = "1h";
      };
    };
  };
}
