# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# Maintainer: Amanoel Dawod <amoka at amanoel dot com>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgname=memstrack
pkgver=0.2.5
# Below the AUR's next release: its 0.2.2-1 is out of date, until it has 0.2.5
pkgrel=0.1
pkgdesc="A memory allocation trace, like a hot spot analyzer for memory allocation"
arch=(x86_64 aarch64)
url="https://github.com/ryncsn/memstrack"
license=(GPL-3.0-or-later)
depends=(glibc ncurses)
optdepends=('dracut: to trace the allocations of early boot (its 84memstrack module)')
source=(
  "$pkgname-$pkgver.tar.gz::$url/archive/v$pkgver.tar.gz"
  memstrack-perf-sys-oob.patch
)
sha512sums=('a344c03b39780bdb223bd2d4e195f0977e07f3a53fc8ed823fa15a612441b432ff0818ff84f272abdedcee80d616f461bbabee876ee6129a76ed944b2ce74430'
  '4c0c596d2f6936503b25cd71c43331eed25733a4fae04a54a109a95f202c98c7613562837599034aa21b7c906ae703adc13157d827836e6d10a8288a2f100d46')
b2sums=('f192d234ac237a682e908b21d2a8cfc62e9358c87ece8a996e8cb2e3db3e720c520957ef3658462b26895f285165957088af2870a9de510a96dab799806601d9'
  'ed3bf259bce949813436130b0daec056e0fca2b487983e2a5aed571bf4872fb7647240ca8d207e0bf69bdea62adc9e082135e013bc1e0caa0bf843e03e230ea3')

prepare() {
  cd "$pkgname-$pkgver" || exit
  # The parser of the tracepoints' formats wrote is_signed, a bool, as a short
  # (two bytes, into the next field), and didn't check its tokens
  # upstream: backport ryncsn/memstrack@acca196e30fb
  patch -Np1 -i ../memstrack-perf-sys-oob.patch
}

build() {
  cd "$pkgname-$pkgver" || exit
  make
}

check() {
  cd "$pkgname-$pkgver" || exit
  make unittests-run
}

package() {
  cd "$pkgname-$pkgver" || exit
  # Not dracut-module-install: Arch Linux's dracut ships the module itself
  make DESTDIR="$pkgdir" install
  install -Dm644 README.md -t "$pkgdir/usr/share/doc/$pkgname"
}
