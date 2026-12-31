# Render docs/reference/ from the declarations of the module, the parser and the instance file.
{
  self,
  pkgs,
  python,
}:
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

  nixosOptions = pkgs.writeText "nixos-options.md" ''
    # NixOS module options

    `just docs` writes this file from `nix/module.nix`. Do not edit it.
    Each option is below `services.gitlab-runnerctl`.

    | Option | Type | Default | Meaning |
    | --- | --- | --- | --- |
    ${lib.concatMapStringsSep "\n" row options}
  '';
in
pkgs.runCommand "gitlab-runnerctl-docs" { nativeBuildInputs = [ python ]; } ''
  mkdir "$out"
  cp ${nixosOptions} "$out/nixos-options.md"
  PYTHONPATH=${../src} python ${./reference.py} "$out"
''
