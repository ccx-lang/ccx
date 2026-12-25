#!/bin/sh
# The pre-commit hook also filters out .md paths with rename detection disabled.
# A failed diff, including a missing revision, must leave the full CI enabled.
[ "$#" -eq 2 ] || exit 2
git diff --quiet --no-ext-diff --no-renames "$1" "$2" -- . ':(exclude)*.md'
