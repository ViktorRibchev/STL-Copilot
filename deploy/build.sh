#!/bin/sh
# Komodo runs this on clone and pull of the repo resource `stl-copilot` (iac komodo/repo.toml): build the image the
# iac stack `stl-copilot` runs, tagged with upstream's VERSION (app/__init__.py, must stay x.y.z) and
# our revision. The stack pins that tag (pull_policy: never), so a release is: bump `rev` here, then the tag in iac.
set -eu
rev=7
cd "$(dirname "$0")/../STL-Copilot"
version=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' app/__init__.py)
docker build --pull -t "stl-copilot:$version-r$rev" .
echo "built stl-copilot:$version-r$rev"
