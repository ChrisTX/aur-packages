# Maintainer: Bruno Pagani <archange@archlinux.org>
# Maintainer: Filipe Laíns (FFY00) <lains@archlinux.org>
# Maintainer: Frederik Schwan <freswa at archlinux dot org>
# Contributor: Mirco Tischler <mt-ml at gmx dot de>

pkgbase=fwupd
pkgname=(
  fwupd
  fwupd-docs
  fwupd-modemmanager
)
pkgver=2.1.10
# Above Arch's release (2.1.10-2), which doesn't carry the fix: a local build
# with the fix of fwupd/fwupd#11154 (swap files on an encrypted btrfs reported as
# unencrypted), PR #11415, not merged yet
pkgrel=2.1
pkgdesc="Simple daemon to allow session software to update firmware"
arch=(x86_64)
url='https://github.com/fwupd/fwupd'
license=(LGPL-2.1-or-later)
depends=(
  bash
  curl
  fwupd-efi
  glib2
  glibc
  gnutls
  hicolor-icon-theme
  libdrm
  libgcc
  libusb
  libmnl
  libxmlb
  passim
  polkit
  shared-mime-info
  sqlite
  systemd-libs
  tpm2-tss
  udisks2
  xz
  zlib
)
makedepends=(
  bash-completion
  gi-docgen
  git
  gnu-efi-libs
  gobject-introspection
  libcurl.so
  libmbim libmbim-glib.so
  libmm-glib libmm-glib.so
  libpassim.so
  libqmi libqmi-glib.so
  meson
  noto-fonts
  noto-fonts-cjk
  pandoc
  python-cairo
  python-dbus
  python-dbusmock
  python-gobject
  umockdev
  vala
  valgrind
)
optdepends=(
  "bluez: Update bluetooth devices"
)
source=(
  "git+https://github.com/fwupd/fwupd.git#tag=${pkgver}?signed"
  fwupd.sysusers
  fwupd-refresh.rules
  fwupd-linux-swap-btrfs.patch
)
sha512sums=('7c5032d64a5354dca3c42f19ddaff18cd0b8cb4f3ceaffde6c1a690bd40a07cbdc49116fc2af491812c5bb722613f748b5e1ce5b28cc98bec880f1d29cdd2930'
            'f9a99c60786a2b98e0de439a9288af61b2c0716f8339a4c93e2df7108d2a7f9ef8128967dcaa1e12022ffa647945bf5eb3749e38cac83e00a28cbc5b015fbee9'
            '21e04acbae83d8ca548d6e7f9b2344e7b4dc8e1ab1c0a7799ded3160c99c54c2116b158a559d2b3243e960a6e4c72a3391599d68327209fa79a291622de3c1b8'
            '71498e833895e0382d0df2ce1fbab9eb53c33d3805d226596fd38a3fa4befed8a4aa70ce16f55fb3818c0923c14acab91db91982eab750f70ebbf73fc106516f')
b2sums=('726eb238f47b2341fe3476890614a9de63cdf669959f74a2477720b1e823e75cb7213d2494926f8c06126836c21258355fe7fb9a8a3590fe57d79b4d05e6ec54'
        'c294c6dd324c0ad0d752affdc459d427d34f4bf865def099ac0e25db6b5dfbfcf645ca325e4e7732d1256e75c624ff27094d5c814726909c7e348128a9dd93f9'
        'b9e1c1c66452adb29378cbb42bd18152a2760750696644ee8dd4c09c6f23116d3e66fd405fc69c4694a5ea0f47b75d5959356a12da56ab1cc8345fe926098b3b'
        'e7452c5e4465899158446419a970f44baa833aa73b5d6f9e4a8a3a5aab823a3b6eeab5f6001b03f9e8d945c534363387cbb3f91967e2a89f15bfc23757460aae')
validpgpkeys=(163EB50119225DB3DF8F49EA17ACBA8DFA970E17) # Richard Hughes <richard@hughsie.com>

prepare() {
  cd fwupd
  # linux-swap: detect encrypted swap files on btrfs
  # https://github.com/fwupd/fwupd/pull/11415 for #11154
  patch -Np1 -i ../fwupd-linux-swap-btrfs.patch
}

build() {
  local meson_options=(
    -D docs=enabled
    -D efi_binary=false
    -D supported_build=enabled
    -D systemd_unit_user=fwupd
    -D p2p_policy=none
  )

  # HSI (Host Security ID) is x86-only in fwupd's meson.build;
  # arch-meson uses --auto-features=enabled which turns it on and then
  # the require(cpu in ['x86','x86_64']) check fails on other arches.
  [[ "$CARCH" != x86_64 && "$CARCH" != i686 ]] && meson_options+=(-D hsi=disabled)

  arch-meson ${pkgname} build "${meson_options[@]}"
  meson compile -C build
}

check() {
  meson test -C build --print-errorlogs
}

_pick() {
  local p="$1" f d; shift
  for f; do
    d="$srcdir/$p/${f#$pkgdir/}"
    mkdir -p "$(dirname "$d")"
    mv "$f" "$d"
    rmdir -p --ignore-fail-on-non-empty "$(dirname "$f")"
  done
}

package_fwupd() {
  depends+=(
    curl libcurl.so
    passim libpassim.so
  )
  optdepends=(
    'fwupd-modemmanager: Update modem firmware'
    'python-dbus: Firmware packaging tools'
    'python-gobject: Firmware packaging tools'
  )
  provides=(libfwupd.so)
  backup=(
    'etc/fwupd/fwupd.conf'
    'etc/fwupd/remotes.d/lvfs-testing.conf'
    'etc/fwupd/remotes.d/lvfs.conf'
    'etc/fwupd/remotes.d/vendor-directory.conf'
  )

  meson install -C build --destdir "${pkgdir}"
  # Add fwupd user https://bugs.archlinux.org/task/79653
  install -D -m644 fwupd.sysusers "${pkgdir}"/usr/lib/sysusers.d/fwupd.conf
  # Remove the tests
  rm -r "${pkgdir}"/usr/{lib,share}/installed-tests/
  # Conflicts with the dbxtool package
  mv "${pkgdir}"/usr/bin/{,fwupd-}dbxtool
  mv "${pkgdir}"/usr/share/man/man1/{,fwupd-}dbxtool.1
  # Remove msr module-load config as it is built-in
  rm -f "${pkgdir}"/usr/lib/modules-load.d/fwupd-msr.conf
  # Compile Python scripts
  python -m compileall -d /usr/share "${pkgdir}"/usr/share
  python -O -m compileall -d /usr/share "${pkgdir}"/usr/share

  install -Dm644 -t "${pkgdir}"/usr/share/polkit-1/rules.d fwupd-refresh.rules

  _pick docs "${pkgdir}"/usr/share/doc/{,fwupd/}{libfwupdplugin,libfwupd}
  _pick modemmanager "${pkgdir}"/usr/lib/fwupd-${pkgver}/libfu_plugin_modem_manager.so
}

package_fwupd-docs() {
  pkgdesc="Simple daemon to allow session software to update firmware - documentation"
  depends=()
  mv docs/* "${pkgdir}"
}

package_fwupd-modemmanager() {
  pkgdesc="ModemManager plugin for fwupd"
  depends=(
    "fwupd=${pkgver}-${pkgrel}"
    glib2
    glibc
    libgcc
    libmbim libmbim-glib.so
    libmm-glib libmm-glib.so
    libqmi libqmi-glib.so
    libxmlb
  )
  optdepends=()
  mv modemmanager/* "${pkgdir}"
}
