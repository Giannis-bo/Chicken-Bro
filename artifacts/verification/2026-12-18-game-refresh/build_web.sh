#!/bin/bash
# Isolated source only. Refuse to clobber a previous validation build.
set -euo pipefail
root="$(dirname "$PWD")"
export WOW_POE2_TREE_ART_ROOT="$root/work/poe2-tree-art"
export WOW_TARO_ISOLATED_BUILD=1 NODE_ENV=production npm_config_update_notifier=false
export NODE_OPTIONS=--max-old-space-size=1600
for target in candidate production; do
  (
    export WOW_TARO_OUTPUT_ROOT="dist/${target}-$1" WOW_APP_ENV="$target"
    out="apps/mini-taro/$WOW_TARO_OUTPUT_ROOT"
    test ! -e "$out"
    if [[ "$target" = candidate ]]; then
      export WOW_H5_PUBLIC_PATH=/poe2-candidate/ WOW_TEST_LOGIN_UI=1
      export WOW_WEB_CSRF_COOKIE_NAME=__Host-chickenbro-poe2-candidate-csrf
      export WOW_API_V2_PREFIX=/poe2-candidate/api/v2 WOW_WEB_AUTH_API_PREFIX=/poe2-candidate/api/v2
    else
      export WOW_H5_PUBLIC_PATH=/ WOW_TEST_LOGIN_UI=0
      export WOW_WEB_CSRF_COOKIE_NAME=__Host-chickenbro-csrf
      export WOW_API_V2_PREFIX=/api/v2 WOW_WEB_AUTH_API_PREFIX=/api/v2
    fi
    log="$root/evidence/build-$target-$1.log"
    nice -n 10 npm run build:h5 > "$log" 2>&1 || { tail -24 "$log"; exit 1; }
    test -s "$out/index.html"
    diff -qr "$WOW_POE2_TREE_ART_ROOT" "$out/poe2-tree-art"
    if [[ "$target" = production ]]; then
      if grep -rFq -- '/poe2-candidate/' "$out/js"; then exit 1; fi
    fi
    (cd "$out" && find . -type f -print0 | sort -z | xargs -0 sha256sum) > "$root/evidence/web-$target-$1.sha256"
    wc -l "$root/evidence/web-$target-$1.sha256"
  )
done
