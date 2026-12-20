# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# Maintainer: Kirkaig <admin at elden-labs dot com>
# Contributor: Tzu-Yu Lee <leejuyuu at google dot com>
# Contributor: Luis Martinez <luis dot martinez at disroot dot org>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgname=sqls
pkgver=0.2.48
# Below the AUR's next release: its 0.2.45-1 is out of date, until it has 0.2.48
pkgrel=0.1
pkgdesc="Language Server Protocol implementation for SQL"
arch=(i686 pentium4 x86_64 armv7h aarch64)
url="https://github.com/sqls-server/sqls"
license=(MIT)
depends=(glibc)
makedepends=(go)
optdepends=(
  'mariadb-clients: for MySQL and MariaDB'
  'postgresql: for PostgreSQL'
  'sqlite: for SQLite'
)
source=("$pkgname-$pkgver.tar.gz::$url/archive/v$pkgver.tar.gz")
sha512sums=('7a994fd9d4f308d074255e81a0015bed84f295a2aabde3bc75435c5b081fcd4772500ecce86c2a986d7876e40f46fedad0ae9bed529f8fc3a44450dbf98f9d61')
b2sums=('c5df17fd30bd4f1f64438ef785aa5e06770bc09a33ecf35fe59be1a9a4e889b8a760e0378c6decde4f72247c28cbfa58472cf23d115c65f6006b8f8ae7c5ce8b')

prepare() {
  cd "$pkgname-$pkgver" || exit
  local -x GOPATH="$srcdir/go"
  go mod download -modcacherw
}

build() {
  cd "$pkgname-$pkgver" || exit
  local -x GOPATH="$srcdir/go"
  local -x CGO_CPPFLAGS="$CPPFLAGS"
  local -x CGO_CFLAGS="$CFLAGS"
  local -x CGO_CXXFLAGS="$CXXFLAGS"
  local -x CGO_LDFLAGS="$LDFLAGS"
  local -x GOFLAGS="-buildmode=pie -trimpath -ldflags=-linkmode=external -mod=readonly -modcacherw"
  go build -o sqls .
}

check() {
  cd "$pkgname-$pkgver" || exit
  local -x GOPATH="$srcdir/go"
  local -x GOFLAGS="-mod=readonly -modcacherw"
  go test ./...
}

package() {
  cd "$pkgname-$pkgver" || exit
  install -Dm755 sqls -t "$pkgdir/usr/bin"
  install -Dm644 LICENSE -t "$pkgdir/usr/share/licenses/$pkgname"
  install -Dm644 README.md -t "$pkgdir/usr/share/doc/$pkgname"
}
