#!/bin/bash
# Run with sudo. Verify both generations of code before importing either.
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd /var/lib/chickenbro-refresh-20261218
case "${1-}" in verify|check-recovery|rollback) ;; *) exit 64 ;; esac
case "${2-}" in candidate|production) ;; *) exit 64 ;; esac
[[ $# -eq 2 ]]
sha256sum -c --quiet - <<'REVIEW_HASHES'
45db23414d8fed56ea7536e1e15c5f5cd4620d0de89fd077157e8d6f74c1cc51  activate_web.py
d7b2e4ea7ffc2194dbc8a71fa8296e39d6247487b05b0677c0441ba458753a8e  activate_candidate.py
b14bc05c965a62028ce0833cd139f4a575e9a119a4c1403e90c891c1c8abed6c  stage_release.py
560499d21172276693fede74f506a3b46ea1525d6e08728c758523a1f54fb78a  release_common.py
b156307cc89e6ffb6ec045dd8ccf30aa0fffdb9e5e8bc5b7ab35f2c022b67e4e  stage_official.py
e44af0cdc4ba8587bd780201e05455298a952b3383483538ddee743e55bc76d2  review-0802/review_guard.py
eefe1c7c0c0cb395048580ee1d70f4b95d9e8b1a0d7aae09b8dd685869da6626  review-0802/activate_review.py
9ab5d0b87bdb02216a32727862fc828b9cfa2724bb65bca1d8325d98ec0fa4ed  review-0802/stage_review.py
2e20b0a8fc4eab90fcde3c0030babf9d7e52cf67161984426959efc98d005836  v2/manifest.json
e15f8c2df399edbfdf7b5450a52cd57d60ccd6a8007fda761f74f354dc41df22  v5/manifest.json
REVIEW_HASHES
exec /opt/chickenbro-runtime/bin/python -E -s -B review-0802/activate_review.py "$1" "$2" v5 e15f8c2df399edbfdf7b5450a52cd57d60ccd6a8007fda761f74f354dc41df22 normal
