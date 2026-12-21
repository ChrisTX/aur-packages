# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# Maintainer: TBK <aur at jjtc dot eu>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgname=termius
pkgver=10.4.1
# Below the AUR's next release: its 9.41.1-1 is out of date, until it has 10.4.1
pkgrel=0.1
# The snap's revision of this version: snap info termius-app, or the details of
# https://api.snapcraft.io/api/v1/snaps/details/termius-app (X-Ubuntu-Series: 16)
_snaprev=277
pkgdesc="Desktop SSH Client"
arch=(x86_64)
url="https://www.termius.com/"
license=(LicenseRef-Termius)
depends=(
  alsa-lib
  at-spi2-core
  dbus
  e2fsprogs
  expat
  gtk3
  keyutils
  libbsd
  libnotify
  libsecret
  libxss
  libxtst
  nss
  util-linux-libs
  xdg-utils
)
optdepends=('libappindicator-gtk3: for the tray icon')
makedepends=(squashfs-tools)
# Prebuilt binaries without debug symbols, which stripping only breaks
options=(!strip !debug)
source=(
  "$pkgname-$pkgver.snap::https://api.snapcraft.io/api/v1/snaps/download/WkTBXwoX81rBe3s3OTt3EiiLKBx2QhuS_$_snaprev.snap"
  termius.desktop
  termius.txt
)
sha512sums=('de441e24ced6b609376de4f139f9c0dd22b79f3d4cc01b1eae041ae8725e35dfba46d0cc3f2913516b28f8263ef20243759b8ce7cd3a9f3edf48d1a873c52dfe'
  'f1ce576d42a624842c9d08807c11580421b708b4bd7fac3aa9874769735df87566012e8fc0f993b08618f31d2f38588cd83d8572a2700f35d42e2761984ca5d0'
  '7097362e7b9946af01383c2e1850bb2137574f5272089ab3953577dc267c6c3c3fc33e06f54de3117e5229093f7ab463014c8f524681b8c81e3231078f09818a')
b2sums=('19bd8a746bd16093823edcadabe1d47253f17f17a33d12c009021e65f3b5e61068bb346a18192c6f47a97f6e618aa0d357fecf0c5440f364eedc24d7e4aa02da'
  '60c8056041797cd4189d32f88dd0be0df0248edd6765c5820e2920bf05481f18e578769e47e5786c9009d889019c2a0a188f294c75c0f0e938868e6033d5d659'
  'fb58bcf4b9d0ead2c0d89f2cbc32a00e8a6697607af68d57e57101b0ef02fe403e78ab169da474bb489f70988f4cd141896598716f5e5f54b1061453356b93c9')

prepare() {
  # Since 10.0 the application is in app/ of the snap, with its licences
  unsquashfs -f -d "$pkgname" "$pkgname-$pkgver.snap" app meta/gui/icon.png
}

package() {
  cd "$pkgname" || exit
  install -dm755 "$pkgdir/opt/$pkgname"
  cp -R --no-preserve=ownership app/. "$pkgdir/opt/$pkgname"
  install -Dm644 -t "$pkgdir/usr/share/licenses/$pkgname" \
    "$srcdir/termius.txt" app/LICENSE.electron.txt app/LICENSES.chromium.html
  rm -- "$pkgdir/opt/$pkgname/LICENSE.electron.txt" "$pkgdir/opt/$pkgname/LICENSES.chromium.html"

  install -dm755 "$pkgdir/usr/bin"
  ln -s "/opt/$pkgname/termius-app" "$pkgdir/usr/bin/$pkgname"
  install -Dm644 "$srcdir/termius.desktop" -t "$pkgdir/usr/share/applications"
  install -Dm644 meta/gui/icon.png "$pkgdir/usr/share/pixmaps/$pkgname.png"
}
