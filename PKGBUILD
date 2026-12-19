# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# Maintainer: nlion <nlion at nlion dot nl>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

# Quoted: shellcheck takes arch-manwarn for arithmetic on $arch otherwise (SC2100)
pkgname='arch-manwarn'
pkgver=1.4.1
# Above the AUR's 1.4.1-1: built against OpenSSL 4, until the AUR's next release
pkgrel=1.1
pkgdesc="Rust-based pacman hook that blocks updates if unread Arch News posts require manual intervention"
arch=(x86_64 aarch64)
url="https://github.com/NLion74/arch-manwarn"
license=(Unlicense)
depends=(glibc libgcc openssl pacman)
makedepends=(cargo)
conflicts=(informant)
source=(
  "$pkgname-$pkgver.tar.gz::$url/archive/refs/tags/v$pkgver.tar.gz"
  arch-manwarn-openssl-4.patch
)
sha512sums=('d93f9c88925f4f1614296b4e0eb343c99f3fa1a8a2509f8827ee5b3a71d200ba020e6e4f447f1557a34f4aeefaca713c88ddeb2425e112b5f887a3f820ff874c'
  '512340ae62ba4f2361b6d8610204e2ad75cacdab3daa287416d300e4e980a3905fd93c3bbf0f174934c1eb6cb40c7bde24fca5ab5b264b7a464d7f85c8616378')
b2sums=('317ad7cd09d7e7a55ed65589a66247408a1cd0dc42a8c50d9d3e9e700d1b68d8f51aa676bdd7faf5217b9816379ec5dd05fee9e482b74d7b528fbc8e508824b2'
  '0a3dcc622dda118ec20eb1b054230ca2392218a23e5492117f5a2580da349a7d9e435256dc721c8121c6ea1f9bab02781aec648052ead7e78b0a1f4b274f68c5')

prepare() {
  cd "$pkgname-$pkgver" || exit
  # The lock file's openssl-sys 0.9.111 refuses OpenSSL 4; its current release supports it
  # upstream: pending NLion74/arch-manwarn#40
  patch -Np1 -i ../arch-manwarn-openssl-4.patch
  cargo fetch --locked --target "$(rustc --print host-tuple)"
}

build() {
  cd "$pkgname-$pkgver" || exit
  cargo build --frozen --release
}

check() {
  cd "$pkgname-$pkgver" || exit
  cargo test --frozen
}

package() {
  cd "$pkgname-$pkgver" || exit
  install -Dm755 target/release/arch-manwarn -t "$pkgdir/usr/bin"
  install -Dm644 hooks/00-arch-manwarn.hook -t "$pkgdir/usr/share/libalpm/hooks"
  install -Dm644 LICENSE -t "$pkgdir/usr/share/licenses/$pkgname"
  install -Dm644 README.md -t "$pkgdir/usr/share/doc/$pkgname"
  install -Dm644 man/arch-manwarn.1 -t "$pkgdir/usr/share/man/man1"
}
