#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p outputs/writeup
latexmk -xelatex -interaction=nonstopmode -halt-on-error \
  -outdir=outputs/writeup writeup.tex
cp outputs/writeup/writeup.pdf writeup.pdf
