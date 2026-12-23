#!/usr/bin/env bash
# Puts a release image in the registry without rebuilding it. See docs/RELEASES.md.
#
#   release-image.sh push ARCHIVE IMAGE VERSION DIGEST
#       Copies the image in an OCI archive to IMAGE:VERSION-candidate.
#   release-image.sh promote IMAGE VERSION DIGEST
#       Gives the image already at IMAGE@DIGEST the tag IMAGE:VERSION.
#
# DIGEST is the digest of the image index, which covers every platform, the SBOM and the build provenance.
# It is worked out here from the index's own bytes, before and after the copy, and any difference stops
# the release. A tag that already points at DIGEST is left as it is, so a step can be run again. A tag that
# points at anything else is never moved.
set -euo pipefail

usage() { sed -n '2,7s/^# \{0,1\}//p' "$0"; exit 2; }
fail() { echo "::error::$1"; exit 1; }
digest_of() { skopeo inspect --raw "$1" | sha256sum | awk '{ print "sha256:" $1 }'; }

case "${1:-}:$#" in
  push:5) source="oci-archive:$2" image="$3" version="$4" digest="$5" tag="$4-candidate" ;;
  promote:4) image="$2" version="$3" digest="$4" tag="$3" source="docker://$2@$4" ;;
  *) usage ;;
esac
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "::error::Version must look like 0.3.1"; exit 2; }
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "::error::Not an image digest: ${digest}"; exit 2; }

# The list, not a lookup of the one tag: a registry that does not answer stops here instead of reading as "free".
tags=$(skopeo list-tags "docker://${image}" | jq -r '.Tags[]')
if grep -Fxq -- "$tag" <<< "$tags"; then
  current=$(digest_of "docker://${image}:${tag}")
  [ "$current" = "$digest" ] || fail "${image}:${tag} is already ${current}, not ${digest}. Release the next patch."
  echo "${image}:${tag} is already ${digest}."
  exit 0
fi

found=$(digest_of "$source")
[ "$found" = "$digest" ] || fail "${source} is ${found}, not the tested ${digest}. Nothing was copied."

skopeo copy --all --preserve-digests "$source" "docker://${image}:${tag}"

result=$(digest_of "docker://${image}:${tag}")
[ "$result" = "$digest" ] || fail "${image}:${tag} is ${result}, not the tested ${digest}."
echo "${image}:${tag} is ${digest}."
