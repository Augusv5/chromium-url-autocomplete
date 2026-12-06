#!/bin/sh
# Builds the archive to upload to the KDE Store (and attach to a GitHub release):
#   ./make-release.sh   ->  dist/chromium-url-autocomplete-<version>.tar.gz
set -e
cd "$(dirname "$0")"
VERSION="$(python3 -B chrome_url_autocomplete.py --version)"
PLACEHOLDER="YOUR-GITHUB-""NAME"   # split so a search-and-replace of the placeholder doesn't change this line
if grep -q "$PLACEHOLDER" chrome_url_autocomplete.py README.md; then
    echo "Put your GitHub user name in place of $PLACEHOLDER first:"
    echo "  grep -rl $PLACEHOLDER . | xargs sed -i 's/$PLACEHOLDER/your-name/g'"
    exit 1
fi
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/chromium-url-autocomplete" dist
cp chrome_url_autocomplete.py dbuslite.py install.sh uninstall.sh README.md LICENSE CHANGELOG.md \
   chrome-url-autocomplete.conf.example "$STAGE/chromium-url-autocomplete/"
chmod 755 "$STAGE/chromium-url-autocomplete/"*.sh "$STAGE/chromium-url-autocomplete/chrome_url_autocomplete.py"
tar --owner=0 --group=0 --numeric-owner -C "$STAGE" -czf "dist/chromium-url-autocomplete-$VERSION.tar.gz" \
    chromium-url-autocomplete
echo "Built dist/chromium-url-autocomplete-$VERSION.tar.gz"
