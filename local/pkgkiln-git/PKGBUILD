# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgname=pkgkiln-git
_repo=aur-packages
pkgver=0.1.0.dev0.r2502.g8e444a1
pkgrel=5
pkgdesc="Registries of PKGBUILDs and local pacman repositories, and the upkeep of AUR packages"
arch=(any)
url="https://github.com/ChrisTX/aur-packages"
license=(0BSD)
depends=(
  aurutils
  devtools
  git
  pacman
  pyalpm
  python
)
makedepends=(
  git
  python-build
  python-installer
  python-setuptools
  python-wheel
)
# All of the tests' tools, so that none is skipped: groff renders the man pages, shfmt parses
# PKGBUILDs (the environment check), typos checks commit messages, python-gobject is the tray's
checkdepends=(
  groff
  python-gobject
  python-pytest
  shfmt
  typos
)
optdepends=(
  'nvchecker: for updates, upgrade and the daily check'
  'pacman-contrib: for upgrade (updpkgsums)'
  'jq: for the update checks of some packages'
  'github-cli: for its token, in pins and upgrade'
  'python-gobject: for the tray icon'
  'wl-clipboard: for the tray icon to copy commands'
  'qemu-user-static-binfmt: for builds for aarch64'
  'namcap: to lint packages'
  'prek: for check and the git hooks'
  'shfmt: for check'
  'shellcheck: for check'
  'shellharden: for check'
  'ruff: for check'
  'biome: for check'
  'tombi: for check'
  'rumdl: for check'
  'typos: for check'
  'systemd-lsp: for check'
  'editorconfig-checker: for check'
  'reuse: for check'
  'mypy: for check'
  'bats: for check'
)
provides=(pkgkiln)
conflicts=(pkgkiln)
backup=(etc/sudoers.d/pkgkiln)
source=("git+$url.git")
sha512sums=('SKIP')
b2sums=('SKIP')

pkgver() {
  cd "$_repo" || exit
  local version
  version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)
  printf '%s.r%s.g%s' "$version" "$(git rev-list --count HEAD)" "$(git rev-parse --short=7 HEAD)"
}

build() {
  cd "$_repo" || exit
  python -m build --wheel --no-isolation
  python -m pkgkiln.manpage "$srcdir/man1"
}

check() {
  cd "$_repo" || exit
  python -m pytest
}

package() {
  cd "$_repo" || exit
  python -m installer --destdir="$pkgdir" dist/*.whl
  install -Dm644 -t "$pkgdir/usr/share/man/man1" "$srcdir"/man1/*.1
  # bash and fish load a command's completions by its name: one file for both programs
  local name
  for name in pkgkiln pkgkiln-dev; do
    install -Dm644 completions/pkgkiln.bash "$pkgdir/usr/share/bash-completion/completions/$name"
    install -Dm644 completions/pkgkiln.fish "$pkgdir/usr/share/fish/vendor_completions.d/$name.fish"
  done
  install -Dm644 completions/_pkgkiln -t "$pkgdir/usr/share/zsh/site-functions"
  # The build user, its folders, and its right to the chroot tools
  install -Dm644 system/pkgkiln.sysusers "$pkgdir/usr/lib/sysusers.d/pkgkiln.conf"
  install -Dm644 system/pkgkiln.tmpfiles "$pkgdir/usr/lib/tmpfiles.d/pkgkiln.conf"
  install -dm750 "$pkgdir/etc/sudoers.d"
  install -m440 system/pkgkiln.sudoers "$pkgdir/etc/sudoers.d/pkgkiln"
  install -Dm644 LICENSES/0BSD.txt "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
}
