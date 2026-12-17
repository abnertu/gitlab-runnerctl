{
  description = "Dedicated rootless Podman GitLab Runner manager CLI";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    nix-adapter.url = "github:abnertu/nix-adapter?ref=v0.9.0";
    nix-adapter.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs =
    {
      self,
      nixpkgs,
      nix-adapter,
    }:
    let
      supportedSystems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = nixpkgs.lib.genAttrs supportedSystems;
      # pyproject.toml holds the only version literal.
      inherit (builtins.fromTOML (builtins.readFile ./pyproject.toml)) project;
    in
    {
      nixosModules.default = import ./nix/module.nix { inherit self; };

      packages = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          adapter = nix-adapter.packages.${system}.default;
          runnerctl = pkgs.python3Packages.buildPythonApplication {
            pname = "gitlab-runnerctl";
            inherit (project) version;
            src = ./.;
            format = "pyproject";
            nativeBuildInputs = [ pkgs.python3Packages.setuptools ];
            propagatedBuildInputs = [ adapter ];
            # Tests import the package from the source tree.
            checkPhase = ''
              PYTHONPATH="src:$PYTHONPATH" python -m unittest discover -s tests
            '';
            pythonImportsCheck = [
              "runnerctl.cli"
            ];
          };
        in
        {
          inherit runnerctl;
          default = runnerctl;
        }
      );

      checks = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          runnerctl = self.packages.${system}.runnerctl;
          adapter = nix-adapter.packages.${system}.default;
          python = pkgs.python3.withPackages (ps: [
            ps.setuptools
            adapter
          ]);
        in
        {
          package = runnerctl;

          # Evaluate a sample system with the module, then validate its instance files.
          nixos-module =
            let
              sample = nixpkgs.lib.nixosSystem {
                inherit system;
                modules = [
                  self.nixosModules.default
                  {
                    boot.isContainer = true;
                    system.stateVersion = "26.05";
                    services.gitlab-runnerctl = {
                      enable = true;
                      settings = {
                        provider = "gitlab";
                        gitlab = {
                          url = "https://gitlab.example";
                          health_url = "https://gitlab.example/users/sign_in";
                        };
                      };
                      instances.frontend = {
                        template = "frontend";
                        settings.runner.memory = "8g";
                      };
                      instances.dotnet.template = "dotnet";
                      instances.i3s.template = "fullstack";
                    };
                  }
                ];
              };
              inherit (sample) config;
              file = name: config.environment.etc."gitlab-runnerctl/${name}.toml".source;
              account = name: {
                inherit (config.users.users."gitlab-runner-${name}")
                  group
                  home
                  isSystemUser
                  linger
                  autoSubUidGidRange
                  ;
              };
            in
            pkgs.runCommand "gitlab-runnerctl-nixos-module"
              {
                # The module's wrapper, which passes the caller's own instance files through.
                nativeBuildInputs = [
                  (nixpkgs.lib.findFirst (
                    package: package.name == "runnerctl"
                  ) null config.environment.systemPackages)
                  python
                ];
                # Evaluating the system derivation runs the NixOS assertions; nothing is built.
                toplevel = builtins.unsafeDiscardStringContext config.system.build.toplevel.drvPath;
                accounts = builtins.toJSON {
                  frontend = account "frontend";
                  dotnet = account "dotnet";
                  i3s = account "i3s";
                };
                frontend = file "frontend";
                dotnet = file "dotnet";
                i3s = file "i3s";
                template = ./templates/frontend.toml;
                fullstack = ./templates/fullstack.toml;
              }
              ''
                # runnerctl names an instance after its file, as /etc/gitlab-runnerctl does.
                cp "$frontend" frontend.toml
                cp "$dotnet" dotnet.toml
                cp "$i3s" i3s.toml
                runnerctl --platform nixos --conf frontend.toml --config=dotnet.toml -c i3s.toml validate
                python - <<'EOF'
                import json, os, tomllib

                frontend = tomllib.load(open("frontend.toml", "rb"))
                template = tomllib.load(open(os.environ["template"], "rb"))
                assert "uid" not in frontend and "subordinate_id_start" not in frontend
                assert frontend["gitlab"]["url"] == "https://gitlab.example"
                assert frontend["runner"]["memory"] == "8g"
                for key, value in template["runner"].items():
                    if key != "memory":
                        assert frontend["runner"][key] == value, key
                i3s = tomllib.load(open("i3s.toml", "rb"))
                fullstack = tomllib.load(open(os.environ["fullstack"], "rb"))
                assert i3s["runner"] == fullstack["runner"]
                for name, account in json.loads(os.environ["accounts"]).items():
                    user = f"gitlab-runner-{name}"
                    assert account == {
                        "group": user,
                        "home": f"/home/{user}",
                        "isSystemUser": True,
                        "linger": True,
                        "autoSubUidGidRange": True,
                    }, account
                EOF
                touch "$out"
              '';

          source-lint =
            pkgs.runCommand "gitlab-runnerctl-source-lint"
              {
                nativeBuildInputs = [
                  pkgs.deadnix
                  pkgs.nixfmt
                  pkgs.statix
                ];
              }
              ''
                cd ${./.}
                statix check .
                deadnix --fail .
                find . -name '*.nix' -exec nixfmt --check {} +
                touch "$out"
              '';

          source-format =
            pkgs.runCommand "gitlab-runnerctl-source-format"
              {
                nativeBuildInputs = [ pkgs.ruff ];
              }
              ''
                ruff check --no-cache ${./.}
                ruff format --no-cache --check ${./.}
                touch "$out"
              '';

          python-types =
            pkgs.runCommand "gitlab-runnerctl-python-types"
              {
                nativeBuildInputs = [
                  pkgs.pyright
                  python
                ];
              }
              ''
                pyright --project ${./.} ${./.}/src
                touch "$out"
              '';
        }
      );

      # `nix fmt` formats every Nix and Python file below the current directory.
      formatter = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        pkgs.writeShellApplication {
          name = "runnerctl-format";
          runtimeInputs = [
            pkgs.findutils
            pkgs.nixfmt
            pkgs.ruff
          ];
          text = ''
            find . -name '*.nix' -not -path './.git/*' -exec nixfmt {} +
            ruff check --select I --fix --quiet .
            ruff format --quiet .
          '';
        }
      );

      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          adapter = nix-adapter.packages.${system}.default;
        in
        {
          default = pkgs.mkShell {
            packages = [
              (pkgs.python3.withPackages (ps: [
                ps.setuptools
                ps.pytest
                adapter
              ]))
              pkgs.pyright
              pkgs.ruff
              pkgs.git-cliff
              pkgs.just
            ];
          };
        }
      );
    };
}
