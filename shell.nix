{ pkgs ? import <nixpkgs> { } }:

pkgs.mkShell {
  packages = [
    pkgs.curl
    pkgs.git
    pkgs.jq
    pkgs.rustup
  ];
  # A debug build compiles the parser without optimization, which fortify warns about.
  hardeningDisable = [ "fortify" ];
}
