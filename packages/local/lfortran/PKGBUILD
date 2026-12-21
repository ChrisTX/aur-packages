# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# Maintainer: Carlos Aznarán <caznaranl at uni dot pe>
# Contributor: Ciappi <marco dot scopesi at gmail dot com>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgname=lfortran
pkgver=0.71.0
# Above the AUR's 0.71.0-1, which fails to link against Arch Linux's llvm 23.1.7-2: built with clang
pkgrel=1.1
pkgdesc="Modern interactive LLVM-based Fortran compiler"
arch=(x86_64)
url="https://lfortran.org"
license=(BSD-3-Clause)
depends=(
  clang
  glibc
  kokkos
  libgcc
  libstdc++
  libunwind
  lld
  llvm-libs
  python
  'xeus>=6'
  xeus-zmq
  zlib
)
makedepends=(
  cmake
  cppzmq
  llvm
  pandoc-cli
  re2c
  zstd
)
checkdepends=(
  openmp
  procps-ng
  python
  python-jupyter-client
  python-tomli
)
source=(
  "https://github.com/lfortran/lfortran/releases/download/v$pkgver/lfortran-$pkgver.tar.gz"
  lfortran-cuda-bitcode-members.patch
)
sha512sums=('9f8e39a8ee8deecff0522ad39933de600dc4ec3a9dad0cb655d6bc543c397da46259ed52b84393c767168589259ad088518e62c31ead964319bdfaedbe903994'
  '564d1fc6cc6625e867f60466ba7a3728ee3983178f5f627fe0a965cddf14baaecc627fe29192b524bc986e888575dc85ca8830224adf409832100cb0eed66381')
b2sums=('8670ab4f633e4d4f40e2ddfcdb4d5b7647758aaaa2571c7ad7413b19d6ebf348c21cd2b0028d083ff5455baaabc1702dcbcd5b586cb90319706dc35d71b56db5'
  'c9e30455ea305fbd97a2a0e2ce2b704d4ccd19f2452c85d4c1960a1a5ba6bbd6bc338d35ba5c0aa06865688419acf88af9b7f55e5519c83772612d984086ea8d')

prepare() {
  cd "lfortran-$pkgver" || exit
  # With --gpu=cuda, the link looks for CUDA sources in the archives it links, and fails on a member
  # of LLVM bitcode, as an archive built with LTO has; such members can't carry them, so skip them.
  # The tests' fixture archive is one when built with LTO.
  # upstream: pending lfortran/lfortran#21045
  patch -Np1 -i ../lfortran-cuda-bitcode-members.patch
}

build() {
  # Built with clang, as Arch Linux's static LLVM libraries are: with GCC's LTO, the link of lfortran
  # discards template instances of their COMDAT groups and fails with undefined references.
  local -x CC=clang CXX=clang++
  cmake \
    -S "lfortran-$pkgver" \
    -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX=/usr \
    -DBUILD_SHARED_LIBS=TRUE \
    -DCMAKE_CXX_STANDARD=17 \
    -DWITH_LLVM=yes \
    -DWITH_RUNTIME_LIBRARY=yes \
    -DWITH_RUNTIME_STACKTRACE=yes \
    -DWITH_XEUS=yes \
    -DWITH_KOKKOS=yes \
    -DWITH_ZLIB=yes \
    -DWITH_ZSTD=yes \
    -DUSE_DYNAMIC_ZSTD=yes \
    -Wno-dev
  cmake --build build
}

check() {
  ctest --test-dir build --output-on-failure
}

package() {
  DESTDIR="$pkgdir" cmake --install build
  install -Dm644 "lfortran-$pkgver/LICENSE" -t "$pkgdir/usr/share/licenses/$pkgname"
}
