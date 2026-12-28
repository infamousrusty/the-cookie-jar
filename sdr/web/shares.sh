#!/bin/sh
# shares.sh PROGRAM FOLDER: beside the program, what whoever passes it on has to pass on as
# well: the licence of each module that is in it, and where its exact source is.
set -eu
program=$1
folder=$2
mkdir -p "$folder/sources" "$folder/licences"
cp "$(go env GOROOT)/LICENSE" "$folder/licences/go.txt"
echo "https://go.dev/dl/$(go env GOVERSION).src.tar.gz" >"$folder/sources/go.txt"
go version -m "$program" | awk '$1 == "dep" {print $2, $3, $4}' |
  while read -r module version hash; do
    # A capital letter is written as "!" and the small one there.
    place=$(echo "$module" | sed 's/[A-Z]/!&/g' | tr '[:upper:]' '[:lower:]')
    echo "https://proxy.golang.org/$place/@v/$version.zip $hash" >>"$folder/sources/go.txt"
    from=$(go list -m -f '{{.Dir}}' "$module")
    to=$folder/licences/$(echo "$module" | tr / _)
    mkdir "$to"
    find "$from" -maxdepth 1 -type f \
      \( -iname 'licen[cs]e*' -o -iname 'copying*' -o -iname 'notice*' -o -iname 'unlicense*' \) \
      -exec cp {} "$to" \;
    if [ -z "$(ls "$to")" ]; then
      echo "no licence in $module" >&2
      exit 1
    fi
  done
