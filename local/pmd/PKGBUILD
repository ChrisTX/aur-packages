# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# Contributor: Daniel Poellmann <aur at poellmanndaniel dot de>
# Contributor: Luis Martinez <luis dot martinez at disroot dot org>
# Contributor: Simon Legner <Simon dot Legner at gmail dot com>
# Contributor: David Pugnasse <david dot pugnasse at gmail dot com>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgname=pmd
pkgver=7.30.0
pkgrel=1
pkgdesc="Extensible cross-language static code analyser"
arch=(any)
url="https://pmd.github.io"
# LicenseRef-PMD: PMD's BSD-style licence, with an acknowledgement in the end-user documentation;
# Apache-2.0: parts of PMD (net.sourceforge.pmd.lang.vm) and most of the bundled libraries
license=(LicenseRef-PMD Apache-2.0)
depends=(
  bash
  'java-runtime>=8'
)
# PMD's build needs at least Java 21 (its enforcer rule)
makedepends=(
  java-environment=21
  maven
  unzip
)
_release="https://github.com/pmd/pmd/releases/download/pmd_releases%2F$pkgver/pmd-dist-$pkgver-src.zip"
source=("$pkgname-$pkgver-src.zip::$_release"
  "$pkgname-$pkgver-src.zip.asc::$_release.asc")
sha512sums=('ee4a0437578664c345213f4297707983dc7f464e66b5c5f908b9b546298a76530098d91337f0487e232f5b4f53f37139cc276e22dd7054cf45a12aee97bbc456'
  'SKIP')
b2sums=('7d62293799b0e76fde3cdab77e532c09a8bac75f5f1d5ce763f98ab6afd7e78d15e8f48da634d3e3804146e293f8b132624bee63d0b2d6855a34d83d25a6bacd'
  'SKIP')
# The PMD Release Signing Key <releases@pmd-code.org>, see
# https://docs.pmd-code.org/latest/pmd_userdocs_signed_releases.html
validpgpkeys=(2EFA55D0785C31F956F2F87EA0B5CA1A4E086838)

_mvn() {
  # Maven's repository stays in $srcdir; the release's source has no git, whose commit PMD would
  # record (git-commit-id-maven-plugin), so it keeps its default, "unknown"
  JAVA_HOME=/usr/lib/jvm/java-21-openjdk mvn -B --no-transfer-progress \
    -Dmaven.repo.local="$srcdir/m2" -Dmaven.gitcommitid.skip=true "$@"
}

build() {
  cd "pmd-src-$pkgver" || exit
  # The modules in parallel, a thread for each core
  _mvn package -DskipTests -T 1C
}

check() {
  cd "pmd-src-$pkgver" || exit
  # The tests one module after another, as upstream's CI runs them
  _mvn test
}

package() {
  cd "pmd-src-$pkgver/pmd-dist/target" || exit
  unzip -q "pmd-dist-$pkgver-bin.zip"
  install -d "$pkgdir/usr/share/java/pmd" "$pkgdir/usr/bin"
  cp -r --no-preserve=ownership "pmd-bin-$pkgver/." "$pkgdir/usr/share/java/pmd/"
  # The script finds PMD's folder through its link
  ln -s /usr/share/java/pmd/bin/pmd "$pkgdir/usr/bin/pmd"
  install -Dm644 "pmd-bin-$pkgver/LICENSE" -t "$pkgdir/usr/share/licenses/$pkgname"
}
