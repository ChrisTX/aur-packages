# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# Maintainer: khvalera <khvalera at ukr dot net>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgname=phppgadmin
pkgver=7.14.9
# Above the AUR's 7.14.7-1: our update, until the AUR's next release
pkgrel=1
pkgdesc="A web-based administration tool for PostgreSQL"
arch=(any)
url="https://github.com/ReimuHakurei/phpPgAdmin"
license=(GPL-2.0-or-later)
depends=(
  php-interpreter
  php-pgsql-interpreter
)
backup=(etc/webapps/phppgadmin/config.inc.php)
source=("phppgadmin-$pkgver.tar.gz::$url/archive/refs/tags/v$pkgver-mod.tar.gz")
sha512sums=('bc478f6e41ecfd68159e045906bcac601d7bb7d8ef290de895219179c9ccf7e01af2963c3a792b47d2e778d7533e847a631bad5d813bd105ee9c92e3f9bac107')
b2sums=('cc9a86690a72a2ac647cd092d3e1772a4dc2c9fe979c326159d69dbd2994edc0d1bbb9cd5f43e3ae609178ca055541658495f80ea0eeea92b9a8c6db101919d5')

package() {
  local _instdir="$pkgdir/usr/share/webapps/phppgadmin"
  install -d "$_instdir" "$pkgdir/etc/webapps/phppgadmin"
  cp -a "phpPgAdmin-$pkgver-mod/." "$_instdir"
  cp "$_instdir/conf/config.inc.php-dist" "$pkgdir/etc/webapps/phppgadmin/config.inc.php"
  ln -s /etc/webapps/phppgadmin/config.inc.php "$_instdir/conf/config.inc.php"
}
