#!/usr/bin/env bash
# Purpose: classify names in one file as committed or in-flight (uncommitted) work, so
#   /triage can tell a finding in the user's uncommitted phase work (fold the fix into it:
#   no fixup, CHANGES line, or tripwire) from one in committed code.
# Inputs: FILE NAME... (each NAME is a grep -- pattern, e.g. a test or table name).
# Outputs: one line per name: "<name> HEAD=<count at HEAD> WT=<count in working tree>
#   added_lines=<count on + lines of git diff HEAD>"; HEAD=0 with added_lines>0 = in-flight.
# Origin: 2026-12-01, written by the /triage search agent for the whole-suite test audit.
f=$1; shift
for n in "$@"; do
  head=$(git show HEAD:"$f" 2>/dev/null | grep -c -- "$n")
  wt=$(grep -c -- "$n" "$f")
  added=$(git diff HEAD -- "$f" | grep -c -- "^+.*$n")
  echo "$n HEAD=$head WT=$wt added_lines=$added"
done
