# Maintainer: Levente Polyak <anthraxx[at]archlinux[dot]org>
# Maintainer: Christian Heusel <gromit@archlinux.org>
# Contributor: Pierre Schmitz <pierre@archlinux.de>

pkgname=devtools
epoch=1
pkgver=1.1.0
pkgrel=2
pkgdesc='Tools for Arch Linux package maintainers'
arch=('any')
license=('GPL-3.0-or-later')
url='https://gitlab.archlinux.org/archlinux/devtools'
depends=(
  arch-install-scripts
  awk
  bash
  binutils
  coreutils
  curl
  diffutils
  fakeroot
  findutils
  grep
  jq
  openssh
  parallel
  rsync
  sed
  util-linux

  breezy
  git
  mercurial
  subversion
)
makedepends=(
  asciidoc
  shellcheck
)
optdepends=(
  'btrfs-progs: btrfs support'
  'bat: pretty printing for pkgctl search'
  'nvchecker: pkgctl version subcommand'
)
replaces=(devtools-git-poc)
source=(https://gitlab.archlinux.org/archlinux/devtools/-/releases/v${pkgver}/downloads/devtools-${pkgver}.tar.gz{,.sig}
        devtools-1_1_0-fix-offload-build.patch::https://gitlab.archlinux.org/archlinux/devtools/-/commit/0469d3c902d7b27dd56400e1fb229f47b011c4dc.patch)
validpgpkeys=(
  'E240B57E2C4630BA768E2F26FC1B547C8D8172C8' # Levente Polyak <anthraxx@archlinux.org>
  'F00B96D15228013FFC9C9D0393B11DAA4C197E3D' # Christian Heusel (gromit packager key) <gromit@archlinux.org>
)
sha256sums=('1d11a2859250c388ae39ff7b9d0e5bdfe1e92a4b79d33ce1cca84da6c1c03aaa'
            'SKIP'
            '31f450e6bc271b630989c32d5fea78673c0d7ecab1d0b17bbe895e9b7dc5319e')
b2sums=('1bc7674bddd936371a5f809955ea5fb7a7c97dfc4fa396c7331330b475b5a7303305479f4528f9ec74dd3140fb3c124f4384254ed7c33c91d742a11293735faa'
        'SKIP'
        '8f80fb6199cddfe851c5860fcc0b800cab566af68a3c7668c59fdbefddfe167751e97f1db9ccfca3c951f2adf0ccd16ea151c5158981ad1f59e7c2d6e174a6f1')

prepare() {
  cd ${pkgname}-${pkgver}
  patch --forward --strip=1 --input="${srcdir}/devtools-1_1_0-fix-offload-build.patch"
}

build() {
  cd ${pkgname}-${pkgver}
  make BUILDTOOLVER="${epoch}:${pkgver}-${pkgrel}-${arch}" PREFIX=/usr
}

package() {
  cd ${pkgname}-${pkgver}
  make PREFIX=/usr DESTDIR="${pkgdir}" install
}

# vim: ts=2 sw=2 et:
