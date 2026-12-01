#!/usr/bin/env bash
# scripts/release.sh
#
# Publish a release from local builds: tag the current commit with the version in pyproject.toml (the bare version,
# e.g. 0.1.0-alpha), push the tag, and upload the builds with their .md5 files, and any macOS deltas, to a GitHub
# release with no notes.
# Pre-release versions (with a "-") are marked as pre-releases.
#
# Usage: scripts/release.sh dist/<build> [dist/<build> ...]
#   e.g. scripts/release.sh dist/*-0.1.0-alpha-*.dmg dist/*-0.1.0-alpha-*.delta dist/*-0.1.0-alpha-*.exe
# .md5 files ("<hash>  <file name>") are written when missing and checked when present. A <build>.delta needs its
# <build>.dmg in the same call; its line goes into that DMG's .md5 file, added when missing.
# The App's short notes, src/bmpt/assets/release-notes/<X.Y.Z>.md, are uploaded as release-notes.md: the in-app
# update popup shows them, so the release body may carry longer notes.

set -euo pipefail
cd "$(dirname "$0")/.."

VERSION=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
if [[ $# -eq 0 ]]; then
    echo "usage: $0 <build files>..." >&2
    exit 1
fi
md5_of() { python3 -c 'import hashlib, sys; print(hashlib.md5(open(sys.argv[1], "rb").read()).hexdigest())' "$1"; }
# listed_md5 <.md5 file> <file name>: the hash of the line naming the file, else "alone:<hash>" of a line without a name
listed_md5() {
    awk -v name="$2" '{ sub(/\r$/, ""); file = $NF; sub(/^\*/, "", file) }
        NF > 1 && file == name { found = tolower($1); exit }
        NF == 1 && alone == "" { alone = "alone:" tolower($1) }
        END { print (found != "" ? found : alone) }' "$1"
}

FILES=()
BUILDS=()
DELTAS=()
NAME=Blue-Archive-Modding-and-Patching-Tool
for f in "$@"; do
    [[ $f == *.md5 ]] && continue
    if [[ ! -f $f ]]; then echo "missing: $f" >&2; exit 1; fi
    name=$(basename "$f")
    case "$name" in
        "$NAME-$VERSION-macos-arm64.dmg"|"$NAME-$VERSION-macos-x86_64.dmg"|\
        "$NAME-$VERSION-windows-x64.exe") BUILDS+=("$f") ;;
        "$NAME-$VERSION-macos-arm64.delta"|"$NAME-$VERSION-macos-x86_64.delta") DELTAS+=("$f") ;;
        *) echo "$name is not a $VERSION build" >&2; exit 1 ;;
    esac
done
for f in ${BUILDS[@]+"${BUILDS[@]}"}; do
    name=$(basename "$f")
    hash=$(md5_of "$f")
    if [[ -f $f.md5 ]]; then
        listed=$(listed_md5 "$f.md5" "$name")
        if [[ ${listed#alone:} != "$hash" ]]; then echo "MD5 mismatch: $name" >&2; exit 1; fi
    else
        echo "$hash  $name" > "$f.md5"
    fi
    FILES+=("$f" "$f.md5")
done
for f in ${DELTAS[@]+"${DELTAS[@]}"}; do
    name=$(basename "$f")
    sidecar=
    for build in ${BUILDS[@]+"${BUILDS[@]}"}; do
        if [[ $build -ef ${f%.delta}.dmg ]]; then sidecar=$build.md5; fi
    done
    if [[ -z $sidecar ]]; then echo "$name needs its disk image in the same call" >&2; exit 1; fi
    hash=$(md5_of "$f")
    listed=$(listed_md5 "$sidecar" "$name")
    if [[ -z $listed || $listed == alone:* ]]; then
        # a last line without a newline would run into the new one
        if [[ -n $(tail -c 1 "$sidecar") ]]; then echo >> "$sidecar"; fi
        echo "$hash  $name" >> "$sidecar"
    elif [[ $listed != "$hash" ]]; then
        echo "MD5 mismatch: $name" >&2
        exit 1
    fi
    FILES+=("$f")
done
if [[ ${#FILES[@]} -eq 0 ]]; then echo "no build files supplied" >&2; exit 1; fi
for build in ${BUILDS[@]+"${BUILDS[@]}"}; do
    delta=$(basename "${build%.dmg}.delta")
    listed=$(listed_md5 "$build.md5" "$delta")
    if [[ $build == *.dmg && -n $listed && $listed != alone:* && " ${FILES[*]} " != *"$delta "* ]]; then
        echo "warning: $delta is listed in $(basename "$build").md5 but not uploaded" >&2
    fi
done

NOTES="src/bmpt/assets/release-notes/${VERSION%%-*}.md"
if [[ -s $NOTES ]]; then
    STAGE=$(mktemp -d)
    trap 'rm -rf -- "$STAGE"' EXIT
    cp "$NOTES" "$STAGE/release-notes.md"
    FILES+=("$STAGE/release-notes.md")
else
    echo "warning: no $NOTES; the update popup will show the release body" >&2
fi

if ! git diff --quiet || ! git diff --cached --quiet; then
    echo "commit or stash your changes first" >&2
    exit 1
fi
if git rev-parse -q --verify "refs/tags/$VERSION" >/dev/null; then
    if [[ $(git rev-list -n1 "refs/tags/$VERSION") != "$(git rev-parse HEAD)" ]]; then
        echo "tag $VERSION does not point at HEAD" >&2
        exit 1
    fi
else
    git tag -a "$VERSION" -m "$VERSION"
fi
git push origin "refs/tags/$VERSION"

PRERELEASE=()
[[ $VERSION == *-* ]] && PRERELEASE=(--prerelease)
if gh release view "$VERSION" >/dev/null 2>&1; then
    gh release upload "$VERSION" --clobber "${FILES[@]}"
else
    gh release create "$VERSION" --draft --verify-tag --title "$VERSION" --notes "" ${PRERELEASE[@]+"${PRERELEASE[@]}"} "${FILES[@]}"
fi
echo "Draft release $VERSION: ${FILES[*]} (publish it on GitHub)"
