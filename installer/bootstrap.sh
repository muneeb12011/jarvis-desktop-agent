#!/usr/bin/env bash
# First-run setup for Zuvo on macOS and Linux: the same job bootstrap.ps1 does on Windows.
#
#   bash bootstrap.sh -Backend <resources/backend> -Runtime <runtime folder> -Stamp <requirements stamp>
#
# It downloads a pinned, checksum-verified uv, lets uv fetch a private Python 3.11 (nothing is installed
# system-wide and no admin rights are needed), builds a virtual environment and installs Zuvo's packages.
# Progress lines for the setup window: "@@STEP n total text"; a failure: "@@FAIL reason" and exit 1.
set -u

BACKEND="" ; RUNTIME="" ; STAMP=""
while [ $# -gt 0 ]; do
  case "$1" in
    -Backend) BACKEND="$2"; shift 2 ;;
    -Runtime) RUNTIME="$2"; shift 2 ;;
    -Stamp)   STAMP="$2";   shift 2 ;;
    *) shift ;;
  esac
done

TOTAL=4
step() { echo "@@STEP $1 $TOTAL $2"; }
fail() { echo "@@FAIL $1"; exit 1; }

[ -n "$BACKEND" ] && [ -d "$BACKEND" ] || fail "Zuvo's backend files are missing from the app. Reinstall Zuvo."
[ -n "$RUNTIME" ] || fail "No runtime folder was given."
mkdir -p "$RUNTIME" || fail "Couldn't create $RUNTIME."

UV_VERSION="0.5.11"
OS="$(uname -s)"; ARCH="$(uname -m)"
case "$OS-$ARCH" in
  Darwin-arm64)          UV_TARGET="aarch64-apple-darwin";      UV_SHA="695f3640d5b1a4e28de7e36e3a2e14072852dcc6c70bf9e4deec6ada00d516b4" ;;
  Darwin-x86_64)         UV_TARGET="x86_64-apple-darwin";       UV_SHA="7e23d1d892c23f9e74245c4fd3d3e246438ce9b34460f85eee61f784de137b0b" ;;
  Linux-x86_64)          UV_TARGET="x86_64-unknown-linux-gnu";  UV_SHA="14411de26cdea5f5139fafaf2b675b1c633e744dd49c6d6a9fc8817ec065158b" ;;
  Linux-aarch64|Linux-arm64) UV_TARGET="aarch64-unknown-linux-gnu"; UV_SHA="055c329c38a93c01d378349d51cb4d521d1998c8a79355ddc00f863ce451942f" ;;
  *) fail "This computer ($OS $ARCH) isn't supported yet." ;;
esac

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}
fetch() { # url dest
  if command -v curl >/dev/null 2>&1; then curl -fsSL --retry 3 -o "$2" "$1"
  elif command -v wget >/dev/null 2>&1; then wget -q -O "$2" "$1"
  else return 1; fi
}

# 1. uv, the tool that fetches Python and installs packages.
step 1 "Getting the installer tool"
UV="$RUNTIME/uv/uv"
if [ ! -x "$UV" ] || ! "$UV" --version 2>/dev/null | grep -q "$UV_VERSION"; then
  mkdir -p "$RUNTIME/uv"
  TGZ="$RUNTIME/uv/uv.tar.gz"
  fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$UV_TARGET.tar.gz" "$TGZ" \
    || fail "Couldn't download the installer tool. The first run needs an internet connection."
  [ "$(sha256_of "$TGZ")" = "$UV_SHA" ] || { rm -f "$TGZ"; fail "The downloaded installer tool didn't match its checksum, so it wasn't used."; }
  tar -xzf "$TGZ" -C "$RUNTIME/uv" --strip-components=1 || fail "Couldn't unpack the installer tool."
  rm -f "$TGZ"
  chmod +x "$UV"
fi
echo "uv $("$UV" --version 2>/dev/null)"

export UV_PYTHON_INSTALL_DIR="$RUNTIME/python"
export UV_CACHE_DIR="$RUNTIME/uv-cache"
export UV_PYTHON_PREFERENCE="only-managed"

# 2. A private Python 3.11 and Zuvo's own environment.
step 2 "Setting up Python"
VENV="$RUNTIME/venv"
if [ ! -x "$VENV/bin/python" ] || ! "$VENV/bin/python" -c "import sys" >/dev/null 2>&1; then
  rm -rf "$VENV"
  "$UV" venv --python 3.11 "$VENV" || fail "Couldn't set up Python. The first run needs an internet connection."
fi

# 3. Zuvo's packages.
step 3 "Installing Zuvo's packages (a few minutes the first time)"
"$UV" pip install --python "$VENV/bin/python" -r "$BACKEND/requirements.txt" \
  || fail "Couldn't install Zuvo's packages. Check the internet connection and start Zuvo again."
if [ -f "$BACKEND/requirements-voice.txt" ]; then
  # Voice extras are optional: Zuvo still works (typed) if one of them has no build for this computer.
  "$UV" pip install --python "$VENV/bin/python" -r "$BACKEND/requirements-voice.txt" \
    || echo "Some voice packages couldn't be installed; typing still works."
fi

# 4. Done: remember which requirements this environment was built from.
step 4 "Finishing"
echo "$STAMP" > "$VENV/jarvis-requirements.stamp" || fail "Couldn't write $VENV/jarvis-requirements.stamp."
echo "All set."
exit 0
