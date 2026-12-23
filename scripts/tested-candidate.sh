#!/usr/bin/env bash
# Prints the digest of a version's candidate, only if it is a draft release whose every check passed.
# See docs/RELEASES.md.
#
#   tested-candidate.sh VERSION
#
# Needs GH_TOKEN, GITHUB_REPOSITORY and IMAGE, with gh and cosign installed. The digest comes from the
# release's own signed files, and the checks from the finished `ready` job of the run on that version's tag.
set -euo pipefail

version="${1:-}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "::error::Version must look like 0.3.1" >&2; exit 2; }
tag="v${version}"
fail() { echo "::error::$1" >&2; exit 1; }

draft=$(gh release view "$tag" --repo "$GITHUB_REPOSITORY" --json isDraft --jq .isDraft) || fail "${tag} has no candidate. Make one first."
[ "$draft" = "true" ] || fail "${tag} is already released."

commit=$(gh api "repos/${GITHUB_REPOSITORY}/commits/${tag}" --jq .sha)
runs=$(gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/release.yml/runs?branch=${tag}&head_sha=${commit}&per_page=100" --jq '.workflow_runs[].id')
passed=""
for run in $runs; do
  result=$(gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${run}/jobs?per_page=100" --jq '.jobs[] | select(.name == "ready") | .conclusion')
  if [ "$result" = "success" ]; then passed="$run"; break; fi
done
[ -n "$passed" ] || fail "No run on ${tag} passed every check, so there is nothing to release."

files=$(mktemp -d)
trap 'rm -rf "$files"' EXIT
gh release download "$tag" --repo "$GITHUB_REPOSITORY" --dir "$files" >&2
cd "$files"
cosign verify-blob "smpldoc-ce-${tag}.SHA256SUMS" --bundle "smpldoc-ce-${tag}.SHA256SUMS.sigstore.json" \
  --certificate-identity "https://github.com/${GITHUB_REPOSITORY}/.github/workflows/release.yml@refs/tags/${tag}" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com >&2
sha256sum --check --strict "smpldoc-ce-${tag}.SHA256SUMS" >&2
digest=$(sed -n "s|^${IMAGE}@\(sha256:[0-9a-f]\{64\}\)\$|\1|p" "smpldoc-ce-${tag}.image.txt")
[ -n "$digest" ] || fail "The release files of ${tag} name no image digest."
echo "$digest"
