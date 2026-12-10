#!/bin/sh
set -eu

specs=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
pdfs="$specs/pdfs"

verify() {
    (cd "$1" && shasum -a 256 -c "$specs/SHA256SUMS")
}

if [ "${1:-}" = "--check" ] && [ "$#" -eq 1 ]; then
    verify "$pdfs"
    exit
fi
if [ "$#" -ne 0 ]; then
    echo "Usage: sh specs/fetch.sh [--check]" >&2
    exit 2
fi
if verify "$pdfs" >/dev/null 2>&1; then
    echo "All ITU PDFs are already verified in $pdfs"
    exit
fi

mkdir -p "$pdfs"
stage=$(mktemp -d "$pdfs/.fetch.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM

download() {
    endpoint=$1
    item=$2
    destination=$3
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
        --retry 2 --connect-timeout 20 --max-time 240 \
        "https://www.itu.int/rec/$endpoint.asp?id=$item&lang=e&type=items" \
        --output "$destination"
}

while read -r checksum filename; do
    if [ -f "$pdfs/$filename" ] &&
        (cd "$pdfs" && printf '%s  %s\n' "$checksum" "$filename" | shasum -a 256 -c - >/dev/null); then
        cp "$pdfs/$filename" "$stage/$filename"
        continue
    fi
    case "$filename" in
        G992-3_*) archive=T-REC-G.992.3-200904-I ;;
        G992-5_*) archive=T-REC-G.992.5-200901-I ;;
        *!Cor*.pdf)
            item=$(printf '%s' "${filename%.pdf}" | sed 's/!/%21/g')
            download dologin "$item%21PDF-E" "$stage/$filename"
            continue ;;
        *)
            download dologin_pub "${filename%.pdf}%21%21PDF-E" "$stage/$filename"
            continue ;;
    esac
    if [ ! -f "$stage/$archive.zip" ]; then
        download dologin_pub "$archive%21%21ZPF-E" "$stage/$archive.zip"
    fi
    unzip -p "$stage/$archive.zip" "$filename" > "$stage/$filename"
done < "$specs/SHA256SUMS"

verify "$stage"
mv "$stage/"*.pdf "$pdfs/"
