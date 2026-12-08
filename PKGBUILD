# Maintainer: Christian Pfeiffer <cpfeiffer at rev-crew dot info>
# shellcheck disable=SC2034,SC2154
# shellcheck shell=bash

pkgname=lua-resty-openssl
pkgver=1.10.1
pkgrel=1
pkgdesc="OpenSSL bindings for LuaJIT and OpenResty's ngx_http_lua module, with LuaJIT's FFI"
arch=(any)
url="https://github.com/fffonion/lua-resty-openssl"
license=(BSD-2-Clause)
# OpenSSL's libcrypto and libssl through the FFI: those nginx is linked with in nginx, else loaded
# by name. It recognises OpenSSL up to 4.x. Its LuaJIT is the one nginx-mod-lua brings, like the
# other lua-resty packages': pacman takes luajit for Arch Linux's package, which conflicts with
# OpenResty's
depends=(openssl)
optdepends=('lua51-cjson: for JWK (resty.openssl.pkey), which needs a JSON library')
# Upstream's tests, in nginx with the module: Test::Nginx's Perl modules, and cjson and
# lua-resty-string, which they use
checkdepends=(
  lua-resty-string
  lua51-cjson
  nginx
  nginx-mod-lua
  perl-http-response-encoding
  perl-ipc-run
  perl-libwww
  perl-list-moreutils
  perl-test-base
  perl-test-longstring
  perl-text-diff
  perl-uri
)
# Test::Nginx, upstream's test scaffold, for check(): a commit of its master after its release
# 0.32, whose random ports collide between the test files prove runs in parallel (a port is free
# between a file's blocks, when another file can take it), which master fixes with lock files;
# back to a release once there's one after 0.32
# upstream: backport openresty/test-nginx@58cf0d5
_testnginxcommit=ee25abdaa38f8506309aafb8a1949aec92873488
source=(
  "$pkgname-$pkgver.tar.gz::$url/archive/refs/tags/$pkgver.tar.gz"
  "test-nginx-$_testnginxcommit.tar.gz::https://github.com/openresty/test-nginx/archive/$_testnginxcommit.tar.gz"
)
sha512sums=('7f1261e86c22bea9383822ebcb34cf6166fb70c8e34ea7d0e24395981a80bac90803cd32da18a1e73c0ea7cff4364f2e2f61be0743659ee8fb7a47a68f4e813e'
  'dd56f713f519d054bc18363144c28ceda5ccb126713928538d2e638da57f20549efe33f7837c1ac014060a1290add12fa63e320d1117b7d429c15263c3827abb')
b2sums=('a8b84ea3474ec3d414fb0b6e66ee0e59aa57246b9956acc8f70148673195425e93025bfe09afd84edcc32fa12feb5d40cca5228b292e618d06045206483d064a'
  '318d73950a599fa4b4f31d9a03b5f5c2828c5fdf9680a9ec197779e4a30b44cef1772be6a938737ba911a1414e4a5cfb4c9bd4bd349efa10cea11bb90215fa04')

# Leaves out tests of upstream's suite in DIR: a file (NAME) or blocks of it (NAME:N,N,…). A file
# with blocks left out runs without a plan, as the plans count the tests of every block
_skip_tests() {
  local _dir=$1 _entry _file _blocks _before _after
  shift
  for _entry; do
    _file=$_dir/t/${_entry%%:*}.t
    if [[ $_entry != *:* ]]; then
      rm "$_file"
      continue
    fi
    _blocks=${_entry#*:}
    _before=$(grep -c '^--- SKIP$' "$_file" || true)
    awk -v list=",$_blocks," '
      /^ *plan *\(? *tests *=>.*; *$/ { sub(/plan.*/, "plan(\"no_plan\");") }
      { print }
      /^=== TEST [0-9]+:/ { n = $3; sub(":", "", n); if (index(list, "," n ",")) print "--- SKIP" }
    ' "$_file" >"$_file.new"
    mv "$_file.new" "$_file"
    # Every block given exists: a new version may have renumbered them
    _after=$(grep -c '^--- SKIP$' "$_file")
    if ((_after - _before != $(tr ',' '\n' <<<"$_blocks" | wc -l))); then
      printf '%s: not every block of %s found\n' "$_file" "$_blocks" >&2
      return 1
    fi
  done
}

prepare() {
  # ngx.pipe, which needs OpenResty's patch to nginx (socket_cloexec), as nginx-mod-lua's tests do:
  # the file's only test, so the file, as a file whose tests are all skipped fails (no tests run)
  _skip_tests "$pkgname-$pkgver" openssl/ssl/ssl_ctx_server
}

check() {
  cd "$pkgname-$pkgver" || exit
  # The installed module, in random ports and server roots, for parallel tests
  local _modules=/usr/lib/nginx/modules
  local -x TEST_NGINX_BINARY=/usr/bin/nginx TEST_NGINX_RANDOMIZE=1
  local -x TEST_NGINX_LOAD_MODULES="$_modules/ndk_http_module.so $_modules/ngx_http_lua_module.so"
  # Without the nginx modules upstream's CI builds in for some of its tests, the C module of
  # lua-resty-openssl-aux-module and Kong's lua-kong-nginx-module: their switches, as its CI uses
  # them. The FIPS tests only run with TEST_NGINX_FIPS, for an OpenSSL with its FIPS provider
  local -x CI_SKIP_NGINX_C=1 CI_SKIP_KONG_SSL_FUNCS=1
  prove -I "$srcdir/test-nginx-$_testnginxcommit/lib" -j "$(nproc)" -r t
}

package() {
  cd "$pkgname-$pkgver" || exit
  # As upstream's Makefile installs them, for LuaJIT's search path, but not executable
  local _file
  while IFS= read -r -d '' _file; do
    install -Dm644 "$_file" "$pkgdir/usr/share/lua/5.1/${_file#lib/}"
  done < <(find lib -name '*.lua' -print0)
  install -Dm644 -t "$pkgdir/usr/share/doc/$pkgname" README.md CHANGELOG.md
  install -Dm644 -t "$pkgdir/usr/share/licenses/$pkgname" LICENSE
}
