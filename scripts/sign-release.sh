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
# A final version is refused without a signed staging pass (staging_pass.py).
set -euo pipefail

FPR=6B7B038DEB77849F1F615E67CA38831314D6AA09

if [ $# -ne 2 ]; then
  sed -n '2,11p' "$0" >&2
  exit 2
fi
repo=$1
tag=$2
here=$(dirname "$(readlink -f "$0")")
work=${XDG_CACHE_HOME:-$HOME/.cache}/sign-release/$repo/$tag

# Make $work hold exactly the release's assets. A file left by an earlier run is
# kept only if it has the sha256 GitHub reports for that asset now.
fetch_assets() {
  local assets names path name digest
  local -a missing=()
  assets=$(gh release view "$tag" -R "$repo" --json assets -q '.assets[] | "\(.name)\t\(.digest // "")"')
  names=$(cut -f1 <<< "$assets")
  mkdir -p "$work"
  for path in "$work"/*; do
    [ -e "$path" ] || continue
    grep -qxF -- "${path##*/}" <<< "$names" || rm -f -- "$path"
  done
  while IFS=$'\t' read -r name digest; do
    [ -n "$name" ] || continue
    if [ -f "$work/$name" ] && [ "sha256:$(sha256sum < "$work/$name" | cut -d' ' -f1)" = "$digest" ]; then
      continue
    fi
    missing+=(-p "$name")
  done <<< "$assets"
  if [ ${#missing[@]} -gt 0 ]; then
    echo "Downloading $((${#missing[@]} / 2)) file(s) of $repo $tag to $work"
    gh release download "$tag" -R "$repo" -D "$work" --clobber "${missing[@]}"
  fi
}

approved=$(python3 "$here/staging_pass.py" check "$repo" "$tag")
draft=$(gh release view "$tag" -R "$repo" --json isDraft -q .isDraft)
fetch_assets
sums=$(python3 "$here/check-release-assets.py" "$work")
if [ -e "$work/$sums.asc" ]; then
  echo "$repo $tag already has $sums.asc" >&2
  rm -rf -- "$work"
  exit 1
fi

if [ -n "$approved" ]; then
  python3 "$here/staging_pass.py" built "$repo" "$tag" "$approved" "$work"
fi

# gpg's card daemon stays connected to the YubiKey. If a browser or an editor
# has used the card's PIV side since, gpg fails with "Card error" until the
# daemon restarts, so restart it right before signing.
gpgconf --kill scdaemon
echo "Signing $repo $tag $sums with $FPR"
echo "Enter the PIN, then touch the YubiKey as soon as it blinks."
if ! gpg --local-user "$FPR" --armor --detach-sign --output "$work/$sums.asc" "$work/$sums"; then
  echo "Not signed, and nothing was uploaded. Run the same command again; the files are kept in $work" >&2
  exit 1
fi
signer=$(gpg --batch --status-fd 1 --verify "$work/$sums.asc" "$work/$sums" 2>/dev/null | awk '$2 == "VALIDSIG" { print $NF }')
if [ "$signer" != "$FPR" ]; then
  echo "the new signature does not verify against $FPR" >&2
  exit 1
fi

gh release upload "$tag" "$work/$sums.asc" -R "$repo"
if [ "$draft" = "true" ]; then
  gh release edit "$tag" -R "$repo" --draft=false
  echo "Published $repo $tag; release-verify.yml runs on the publish event."
else
  gh workflow run release-verify.yml -R "$repo" -f tag="$tag"
  echo "Signed the published $repo $tag; started release-verify.yml."
fi
rm -rf -- "$work"
