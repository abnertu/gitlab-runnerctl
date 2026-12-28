# Render docs/reference/nixos-options.md from the option declarations of the module.
{ self, pkgs }:
let
  inherit (pkgs) lib;

  evaluated = lib.evalModules {
    modules = [
      self.nixosModules.default
      {
        # Only the options are read, so the NixOS options that the module sets can be absent.
        _module.check = false;
        _module.args = { inherit pkgs; };
      }
    ];
  };

  options = builtins.filter (option: option.visible && !option.internal) (
    lib.optionAttrSetToDocList { inherit (evaluated.options) services; }
  );

  cell = text: lib.replaceStrings [ "|" "\n" ] [ "\\|" " " ] (lib.trim text);

  row =
    option:
    "| `${lib.removePrefix "services.gitlab-runnerctl." option.name}` | ${cell option.type}"
    + " | `${cell option.default.text}` | ${cell option.description} |";
in
pkgs.writeText "nixos-options.md" ''
  # NixOS module options

  `just docs` writes this file from `nix/module.nix`. Do not edit it.
  Each option is below `services.gitlab-runnerctl`.

  | Option | Type | Default | Meaning |
  | --- | --- | --- | --- |
  ${lib.concatMapStringsSep "\n" row options}
''
