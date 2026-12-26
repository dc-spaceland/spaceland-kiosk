#!/bin/bash
# Build and sign a reviewed committed application. Run as your normal user
# on the trusted signing workstation. The private key is never copied.
set -Eeuo pipefail
umask 077
[[ $EUID != 0 ]] || { echo "Do not run the release publisher as root."; exit 1; }
[[ $# == 2 ]] || { echo "Usage: bash make-release.sh /path/to/private.key /path/to/new-output-directory"; exit 1; }
KEY="$(realpath "$1")"
OUTPUT="$(realpath -m "$2")"
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SOURCE"
[[ -f "$KEY" ]] || { echo "Private signing key not found."; exit 1; }
[[ "$KEY" != "$SOURCE/"* ]] || { echo "Keep the private signing key outside the Git clone."; exit 1; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "Commit or restore tracked changes first."; exit 1; }
COMMIT="$(git rev-parse --verify HEAD)"
VERSION="$(git show "$COMMIT:app/web.py" | sed -nE 's/^APP_VERSION="([0-9]+\.[0-9]+\.[0-9]+)"$/\1/p')"
[[ "$VERSION" =~ ^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$ ]] || { echo "Invalid application version."; exit 1; }
# A fixed new output directory outside the repo keeps private and generated
# files out of source history. Refuse to overwrite prior release artifacts.
[[ "$OUTPUT" != "$SOURCE" && "$OUTPUT" != "$SOURCE/"* ]] || { echo "Choose an output directory outside the Git clone."; exit 1; }
[[ ! -e "$OUTPUT" ]] || { echo "Output directory already exists."; exit 1; }
mkdir -m 0700 "$OUTPUT"
git archive --format=tar.gz --output="$OUTPUT/spaceland-kiosk.tar.gz" "$COMMIT" app
python3 - "$OUTPUT" "$VERSION" "$COMMIT" <<'PY2'
import hashlib, json, sys
from pathlib import Path
out, version, commit = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
bundle=out/"spaceland-kiosk.tar.gz"
raw=bundle.read_bytes()
if not 0<len(raw)<=16*1024**2:
    raise SystemExit("Release artifact is outside the updater's size limit.")
manifest={"format":1,"platform":"raspberry-pi-os-trixie-arm64","bootstrap_api":1,
          "state_schema":1,"artifact":bundle.name,"size":len(raw),
          "sha256":hashlib.sha256(raw).hexdigest(),"version":version,"commit":commit}
(out/"manifest.json").write_text(json.dumps(manifest,sort_keys=True,separators=(",",":"))+"\n")
PY2
openssl pkeyutl -sign -rawin -inkey "$KEY" -in "$OUTPUT/manifest.json" -out "$OUTPUT/manifest.sig"
openssl pkeyutl -verify -pubin -inkey platform/release-signing.pub -rawin -in "$OUTPUT/manifest.json" -sigfile "$OUTPUT/manifest.sig"
printf '\nSigned v%s from commit %s. Review and publish these three files:\n' "$VERSION" "$COMMIT"
printf '  %s\n' "$OUTPUT/manifest.json" "$OUTPUT/manifest.sig" "$OUTPUT/spaceland-kiosk.tar.gz"
printf '\nTag: v%s\n' "$VERSION"
