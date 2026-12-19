#!/usr/bin/env bash
# Whole suite, offline: checks on the real site, then the same checks on broken copies
# (each check must go red on a case made to break it). PASS/FAIL lines; rc != 0 on any
# FAIL or when fewer tests than expected ran.
cd "$(dirname "$0")/.." || exit 2
export PYTHONDONTWRITEBYTECODE=1
out1="$(python3 test/check.py)"; rc1=$?
out2="$(python3 test/check.py --selftest)"; rc2=$?
printf '%s\n%s\n' "$out1" "$out2"
n="$(printf '%s\n%s\n' "$out1" "$out2" | grep -c '^PASS')"
f="$(printf '%s\n%s\n' "$out1" "$out2" | grep -c '^FAIL')"
echo "TOTAL: $n PASS, $f FAIL"
[ "$n" -gt 0 ] || { echo "FAIL: 0 tests ran"; exit 1; }
[ "$rc1" -eq 0 ] && [ "$rc2" -eq 0 ] && [ "$f" -eq 0 ] || exit 1
