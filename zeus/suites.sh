#!/usr/bin/env bash
# The other suites and standard Odoo, for Zeus to read: zeus/suites.sh <dir> <version> <this repository>
# Only the code and the readmes, one commit deep. SUITES_TOKEN reads the private ones and is
# never written to disk. A suite that cannot be cloned is left out, with a warning.
set -u
dir=$1 version=$2 self=$3
mkdir -p "$dir"
basic=$(printf 'x-access-token:%s' "$SUITES_TOKEN" | base64 | tr -d '\n')
echo "::add-mask::$basic"
for repo in terrabit-solutions/{bitshop,bitshop_ent,bitshop_delivery,bitshop_edi,bitshop_marketplace,bitshop_vendor,l10n_ro_ent} \
            dhongu/{deltatech,deltatech_service,deltatech_stock_valuation,l10n-romania}; do
  [ "$repo" = "$self" ] && continue
  target="$dir/${repo#*/}"
  (
    case "$repo" in terrabit-solutions/*)
      export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $basic" ;;
    esac
    git clone -q --depth 1 --branch "$version" --filter=blob:none --no-checkout "https://github.com/$repo.git" "$target" \
      && git -C "$target" sparse-checkout set --no-cone '*.py' '*.xml' '*.js' 'readme/*.md' \
      && git -C "$target" checkout -q "$version"
  ) || { echo "::warning::$repo could not be cloned: Zeus judges without it."; rm -rf "$target"; }
  rm -rf "$target/.git"
done
# Standard Odoo, only the code: many paths go through it (a wizard that calls the suite's override).
git clone -q --depth 1 --branch "$version" --filter=blob:none --no-checkout https://github.com/odoo/odoo.git "$dir/odoo" \
  && git -C "$dir/odoo" sparse-checkout set --no-cone '/addons/**/*.py' '/odoo/**/*.py' '!tests/' '!/addons/l10n_*/' '/addons/l10n_ro*/**/*.py' \
  && git -C "$dir/odoo" checkout -q "$version" \
  || { echo "::warning::odoo could not be cloned: Zeus judges without it."; rm -rf "$dir/odoo"; }
rm -rf "$dir/odoo/.git"
ls "$dir"
