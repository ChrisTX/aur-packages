# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# Contributor: Kevin Schoon <me at kevinschoon dot com>
# Contributor: Rafael Dominiquini <rafaeldominiquini at gmail dot com>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgbase=tree-sitter-sql
pkgname=(tree-sitter-sql python-tree-sitter-sql)
pkgver=0.3.13
# Below the AUR's next release: both of its packages are orphaned at 0.3.11
pkgrel=0.1
pkgdesc="SQL grammar for tree-sitter"
arch=(x86_64 aarch64)
url="https://github.com/DerekStride/tree-sitter-sql"
license=(MIT)
makedepends=(
  python-build
  python-installer
  python-setuptools
  python-wheel
)
checkdepends=(
  python-pytest
  python-tree-sitter
)
# The release has the generated parser, which the tag doesn't, so the build
# needs neither tree-sitter generate nor npm; but not the README.md that
# pyproject.toml names, taken from the tag
source=(
  "$pkgbase-$pkgver.tar.gz::$url/releases/download/v$pkgver/$pkgbase-v$pkgver.tar.gz"
  "$pkgbase-$pkgver-README.md::https://raw.githubusercontent.com/DerekStride/tree-sitter-sql/v$pkgver/README.md"
)
# Without a top-level folder: unpacked into one of its own in prepare()
noextract=("$pkgbase-$pkgver.tar.gz")
sha512sums=('4396c1d6957a6b899cdfac49b10e0dd7cdca1aa14f294c6122f36f1a8c4a181831e20f3eba9847cda00e2f5c45fee066c5daaa7c339c2d7d8c31a26ce3745adb'
  '4cc449c77d6ac9b464a139fb076b138c21c0ca0a6f7a17f2179f78470deae35c60d225538b7f0248b39606ed7eb32e15dcad549ccbfed925bebfc92888ff3a80')
b2sums=('137ac62e817eaa36e7579434dfad9b365a29e251b93c5b1c4ca24c57fab8ecaa1a800fa573153d5b750bc970ac1ac127ea1da23d841cb477746383cfa091c65e'
  'f26d4ffb6774817dc2dd0c66db2a63b7cd77710ee566fa973672e99a66ff11eb8a80630f4e56b7cf5356604a9613e6c9bb621b6f320be1852e94c3f461c84ade')

prepare() {
  mkdir -p "$pkgbase-$pkgver"
  bsdtar -xf "$pkgbase-$pkgver.tar.gz" -C "$pkgbase-$pkgver"
  cp "$pkgbase-$pkgver-README.md" "$pkgbase-$pkgver/README.md"
  # The Makefile lags behind the template of tree-sitter init: it doesn't
  # substitute the .pc file's Requires, which needs nothing, as the parser
  # doesn't reuse tree-sitter's allocator
  # upstream: none, the Makefile is older than the .pc template
  sed -i 's/@TS_REQUIRES@//' "$pkgbase-$pkgver/bindings/c/$pkgbase.pc.in"
}

build() {
  cd "$pkgbase-$pkgver" || exit
  # The Makefile's VERSION is still 0.3.11, and it has no DESCRIPTION
  make PREFIX=/usr VERSION="$pkgver" DESCRIPTION="$pkgdesc"
  python -m build --wheel --no-isolation
}

check() {
  cd "$pkgbase-$pkgver" || exit
  rm -rf -- test-env
  python -m venv --system-site-packages test-env
  test-env/bin/python -m installer dist/*.whl
  test-env/bin/python -m pytest bindings/python/tests
}

package_tree-sitter-sql() {
  depends=(glibc)
  optdepends=('tree-sitter: core library')
  groups=(tree-sitter-grammars)
  provides=(libtree-sitter-sql.so)

  # Where editors look for the grammars, as Arch Linux's tree-sitter packages
  install -d "$pkgdir/usr/lib/tree_sitter"
  ln -s /usr/lib/libtree-sitter-sql.so "$pkgdir/usr/lib/tree_sitter/sql.so"

  cd "$pkgbase-$pkgver" || exit
  make DESTDIR="$pkgdir" PREFIX=/usr install
  install -Dm644 README.md -t "$pkgdir/usr/share/doc/tree-sitter-sql"
  install -Dm644 LICENSE -t "$pkgdir/usr/share/licenses/tree-sitter-sql"
}

package_python-tree-sitter-sql() {
  pkgdesc="SQL grammar for tree-sitter: Python binding"
  depends=(glibc python)
  optdepends=('python-tree-sitter: to parse with it')

  cd "$pkgbase-$pkgver" || exit
  python -m installer --destdir="$pkgdir" dist/*.whl
  install -Dm644 README.md -t "$pkgdir/usr/share/doc/python-tree-sitter-sql"
  install -Dm644 LICENSE -t "$pkgdir/usr/share/licenses/python-tree-sitter-sql"
}
