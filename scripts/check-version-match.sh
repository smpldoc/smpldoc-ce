#!/usr/bin/env bash
# Checks that every place that names the release version agrees with VERSION:
# the CHANGELOG section and __version__ in smpldoc/__init__.py.
#
# Usage: check-version-match.sh VERSION   (run from the repository root)
set -uo pipefail

version="$1"
failed=0
fail() { echo "::error::$1"; failed=1; }

[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "::error::Version must look like 0.3.1"; exit 1; }

grep -q "^## \[${version}\] - " CHANGELOG.md \
  || fail "CHANGELOG.md has no '## [${version}] - <date>' section."

package=$(sed -nE 's/^__version__ = "([^"]*)".*/\1/p' smpldoc/__init__.py)
[ "$package" = "$version" ] \
  || fail "smpldoc/__init__.py has __version__ = \"${package}\", not \"${version}\"."

[ "$failed" = 0 ] && echo "CHANGELOG.md and smpldoc/__init__.py both name ${version}."
exit "$failed"
