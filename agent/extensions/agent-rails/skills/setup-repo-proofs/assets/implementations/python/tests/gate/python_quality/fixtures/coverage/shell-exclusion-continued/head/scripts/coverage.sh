#!/usr/bin/env bash
kcov \
  --exclude-path=lib/legacy \
  coverage-out \
  scripts/run.sh
