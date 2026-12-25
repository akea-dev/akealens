#!/bin/sh
# Use the module versions and checksums in the actual copied executable.
set -eu
export GOTOOLCHAIN=local GOPROXY=https://proxy.golang.org
mkdir -p /notices
go version -m /go2rtc > /notices/build.txt
grep -q 'vcs.revision=e220416fd477324be6d4e85491b1b2903a8bf4ee' /notices/build.txt
grep -q 'vcs.modified=false' /notices/build.txt
! grep -q '=>' /notices/build.txt || exit 1
cp /usr/local/go/LICENSE /notices/Go-LICENSE
awk '$1=="dep" { print $2, $3, $4 }' /notices/build.txt > /tmp/deps
test -s /tmp/deps
while read -r module version sum; do
    echo "$module $version"
    go mod download -json "$module@$version" > /tmp/mod
    grep -Fq "\"Sum\": \"$sum\"" /tmp/mod
    dir=$(awk -F'"' '/"Dir":/ { print $4 }' /tmp/mod)
    test -d "$dir"
    target="/notices/$module@$version"
    mkdir -p "$target"
    (cd "$dir" && find . -type f \( -iname 'license*' -o -iname 'notice*' -o -iname 'copying*' -o -iname 'copyright*' -o -iname 'authors*' -o -iname 'patents*' \) -exec cp --parents '{}' "$target/" ';')
    if [ -z "$(find "$target" -type f)" ]; then echo "No notices: $module" >&2; exit 1; fi
done < /tmp/deps
