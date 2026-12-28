# shellcheck shell=bash disable=SC2154  # the two scripts set them
# Shared by build.sh and build-decoders.sh: the sources at fixed commits, and a copy of
# each for whoever gets the image. Needs $work, $prefix and $here.

fetch() { # NAME COMMIT ADDRESS
  local source="$work/$1"
  if [ "$(git -C "$source" rev-parse HEAD 2>/dev/null)" != "$2" ]; then
    rm -rf "$source"
    git init -q "$source"
    git -C "$source" fetch -q --depth 1 "$3" "$2"
    git -C "$source" checkout -q --detach FETCH_HEAD
  fi
  mkdir -p "$prefix/share/sources"
  git -C "$source" archive --format=tar.gz --prefix="$1-$2/" -o "$prefix/share/sources/$1-$2.tar.gz" HEAD
}

fetch_all() { # LIST
  local name commit address
  while read -r name _ commit _ address; do
    fetch "$name" "$commit" "$address"
  done < <(grep -v '^#' "$here/$1")
  cp "$here/$1" "$prefix/share/sources/"
}

built() { # LIST
  echo "built in $prefix:"
  grep -v '^#' "$here/$1" | awk '{print "  " $1, $2}'
}

# What fortified, relocation-proof programs need: they read data of strangers.
export CFLAGS="-O2 -g0 -fstack-protector-strong -D_FORTIFY_SOURCE=3 -fstack-clash-protection"
export CXXFLAGS="$CFLAGS"
export LDFLAGS="-Wl,-z,relro,-z,now"
