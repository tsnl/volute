# The Lean that wrote base.ndjson. Another build of Lean may write other bytes, so this one is named by its commit.
{ pkgs ? import (fetchTarball {
    url = "https://github.com/NixOS/nixpkgs/archive/3ec636362e1816bc2f0888fa0fa2c69f1bc9e504.tar.gz";
    sha256 = "177diqkiwphjyqpk2n6nisayx840x28ksvq99kkyi2xsn37fp4md";
  }) { } }:

pkgs.mkShell { packages = [ pkgs.lean4 ]; }
