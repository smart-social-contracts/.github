#!/usr/bin/env bash
# Sign a GitHub release with the release key and publish it.
#
#   sign-release.sh OWNER/REPO TAG
#
# Downloads every asset, checks them against the checksum file, writes a
# detached signature with the OpenPGP key on the prod YubiKey (PIN, then one
# touch), and uploads it. A draft is then published, which runs the repo's
# release-verify.yml; an already published release gets that check started by
# hand. If it stops, run it again: the files it has are not downloaded twice.
# Every step is printed with its time. A request to GitHub that gets no answer
# is stopped and sent again, three times in all. A draft that has its signature
# already, from a run that stopped before publishing, is only published.
set -euo pipefail

FPR=6B7B038DEB77849F1F615E67CA38831314D6AA09

if [ $# -ne 2 ]; then
  sed -n '2,13p' "$0" >&2
  exit 2
fi
repo=$1
tag=$2
here=$(dirname "$(readlink -f "$0")")
work=${XDG_CACHE_HOME:-$HOME/.cache}/sign-release/$repo/$tag

say() { printf '%s  %s\n' "$(date +%T)" "$*" >&2; }

# github SECONDS WHAT GH_ARGS...: one request, sent again if it fails or takes longer.
github() {
  local seconds=$1 what=$2 try status
  shift 2
  for try in 1 2 3; do
    status=0
    timeout --foreground "$seconds" gh "$@" || status=$?
    [ $status -ne 0 ] || return 0
    [ $status -ne 124 ] || say "GitHub did not answer within $seconds s: $what"
    [ $try -eq 3 ] || { say "Trying again ($((try + 1)) of 3): $what"; sleep 2; }
  done
  say "Stopped at: $what. If gh printed an error above, solve that first. Then run the same command again."
  return 1
}

# The release's files as GitHub has them now: name, sha256 and size, one per line.
list_assets() {
  github 30 "the release's list of files" release view "$tag" -R "$repo" --json assets \
    -q '.assets[] | "\(.name)\t\(.digest // "")\t\(.size / 1024 | ceil) kB"'
}

# Make $work hold exactly the release's assets. A file left by an earlier run is
# kept only if it has the sha256 GitHub reports for that asset now.
fetch_assets() {
  local names path name digest size n=0 total
  assets=$(list_assets)
  [ -n "$assets" ] || { say "$repo $tag has no files"; return 1; }
  names=$(cut -f1 <<< "$assets")
  total=$(grep -c . <<< "$names")
  mkdir -p "$work"
  for path in "$work"/*; do
    [ -e "$path" ] || continue
    grep -qxF -- "${path##*/}" <<< "$names" || rm -f -- "$path"
  done
  say "$total files, kept in $work until the release is signed"
  while IFS=$'\t' read -r name digest size; do
    [ -n "$name" ] || continue
    n=$((n + 1))
    if [ -f "$work/$name" ] && [ "sha256:$(sha256sum < "$work/$name" | cut -d' ' -f1)" = "$digest" ]; then
      say "[$n/$total] $name is here already"
      continue
    fi
    say "[$n/$total] downloading $name ($size)"
    github 300 "download $name" release download "$tag" -R "$repo" -D "$work" --clobber -p "$name" < /dev/null
  done <<< "$assets"
}

say "Reading $repo $tag from GitHub"
draft=$(github 30 "is $tag a draft?" release view "$tag" -R "$repo" --json isDraft -q .isDraft)
case $draft in true | false) ;; *) say "GitHub did not say whether $tag is a draft. Run the same command again."; exit 1 ;; esac
fetch_assets
say "Checking every file against the checksum file"
sums=$(python3 "$here/check-release-assets.py" "$work") || { say "The files do not match. Nothing was signed."; exit 1; }
unchanged() {
  local now
  now=$(list_assets)
  [ "$now" = "$assets" ] || { say "The release's files changed on GitHub meanwhile. Stopping. Run the same command again."; exit 1; }
}
signed_by() { gpg --batch --status-fd 1 --verify "$work/$sums.asc" "$work/$sums" 2>/dev/null | awk '$2 == "VALIDSIG" { print $NF }'; }
if [ -e "$work/$sums.asc" ]; then
  signer=$(signed_by) || signer=""
  if [ "$signer" != "$FPR" ]; then
    say "$sums.asc is on the release already and is not a valid signature of $FPR. Stopping."
    say "If the draft was built again after it was signed, delete it and run this again: gh release delete-asset $tag $sums.asc -R $repo"
    exit 1
  fi
  if [ "$draft" = "false" ]; then
    say "$repo $tag is signed and published already. To check it again: gh workflow run release-verify.yml -R $repo -f tag=$tag"
    rm -rf -- "$work"
    exit 0
  fi
  unchanged
  say "All files match, and the draft has its signature already"
else
  # gpg's card daemon stays connected to the YubiKey. If a browser or an editor
  # has used the card's PIV side since, gpg fails with "Card error" until the
  # daemon restarts, so restart it right before signing.
  say "All files match $sums. Signing it with $FPR"
  gpgconf --kill scdaemon
  say "Enter the OpenPGP PIN, then touch the YubiKey as soon as it blinks."
  if ! gpg --local-user "$FPR" --armor --detach-sign --output "$work/$sums.asc" "$work/$sums"; then
    say "Not signed, and nothing was uploaded. Run the same command again; the files are kept in $work"
    exit 1
  fi
  signer=$(signed_by) || signer=""
  if [ "$signer" != "$FPR" ]; then
    say "The new signature does not verify against $FPR. Nothing was uploaded."
    exit 1
  fi
  unchanged

  say "The signature is valid. Uploading it"
  github 60 "upload $sums.asc" release upload "$tag" "$work/$sums.asc" -R "$repo" --clobber
fi
if [ "$draft" = "true" ]; then
  say "Publishing the release"
  github 60 "publish $tag" release edit "$tag" -R "$repo" --draft=false > /dev/null
  say "Done. Published $repo $tag; release-verify.yml runs on the publish event."
else
  github 60 "start release-verify.yml" workflow run release-verify.yml -R "$repo" -f tag="$tag"
  say "Done. Signed the published $repo $tag; started release-verify.yml."
fi
rm -rf -- "$work"
