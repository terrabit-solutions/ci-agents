#!/usr/bin/env bash
# The other suites and standard Odoo, for Zeus to read:
#   zeus/suites.sh <dir> <version> <this repository> [<previous version>]
# With a previous version, this suite on that branch too, in <dir>/../previous: a bug of 20.0 may be
# fixed on 19.0 already, or be there as well.
# Only the code and the readmes, one commit deep. SUITES_TOKEN reads the private ones and is
# never written to disk. A suite that cannot be cloned is left out, with a warning.
set -u
dir=$1 version=$2 self=$3 previous=${4:-}
mkdir -p "$dir"
basic=$(printf 'x-access-token:%s' "$SUITES_TOKEN" | base64 | tr -d '\n')
echo "::add-mask::$basic"
take() {  # <repository> <branch> <folder>
  (
    case "$1" in terrabit-solutions/*)
      export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $basic" ;;
    esac
    git clone -q --depth 1 --branch "$2" --filter=blob:none --no-checkout "https://github.com/$1.git" "$3" \
      && git -C "$3" sparse-checkout set --no-cone '*.py' '*.xml' '*.js' 'readme/*.md' \
      && git -C "$3" checkout -q "$2"
  ) || { echo "::warning::$1 ($2) could not be cloned: Zeus judges without it."; rm -rf "$3"; }
  rm -rf "$3/.git"
}
for repo in terrabit-solutions/{bitshop,bitshop_ent,bitshop_delivery,bitshop_edi,bitshop_marketplace,bitshop_vendor,l10n_ro_ent} \
            dhongu/{deltatech,deltatech_service,deltatech_stock_valuation,l10n-romania}; do
  [ "$repo" = "$self" ] || take "$repo" "$version" "$dir/${repo#*/}"
done
[ -z "$previous" ] || take "$self" "$previous" "$(dirname "$dir")/previous"
# Standard Odoo, only the code: many paths go through it (a wizard that calls the suite's override).
git clone -q --depth 1 --branch "$version" --filter=blob:none --no-checkout https://github.com/odoo/odoo.git "$dir/odoo" \
  && git -C "$dir/odoo" sparse-checkout set --no-cone '/addons/**/*.py' '/odoo/**/*.py' '!tests/' '!/addons/l10n_*/' '/addons/l10n_ro*/**/*.py' \
  && git -C "$dir/odoo" checkout -q "$version" \
  || { echo "::warning::odoo could not be cloned: Zeus judges without it."; rm -rf "$dir/odoo"; }
rm -rf "$dir/odoo/.git"
ls "$dir"
