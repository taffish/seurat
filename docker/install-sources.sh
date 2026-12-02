#!/usr/bin/env bash
# Prepare a minimal runtime from the pinned official R library. Only the
# RBioFormats loader is adapted; the Seurat package and pixel decoder are unmodified.
set -euo pipefail
provenance=/opt/seurat/share/provenance
jar_dir=/opt/seurat/share/bioformats
library=/opt/export/R
mkdir -p "$provenance" "$jar_dir" "$library"
scratch=$(mktemp -d /tmp/seurat-reader.XXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
cd "$scratch"
fetch() {
    python3 /tmp/fetch-source.py "$1" "$2" "$3"
    printf '%s  %s\n' "$3" "$2" | sha256sum --check --strict -
    printf '%s  %s\n' "$3" "${2##*/}" >> "$provenance/sources.sha256"
    printf '%s\t%s\n' "${2##*/}" "$1" >> "$provenance/sources.tsv"
}
# The release URLs can disappear; the hashes fix identity, not availability.
fetch https://downloads.openmicroscopy.org/bio-formats/8.5.0/artifacts/bioformats_package.jar "$jar_dir/bioformats_package-8.5.0.jar" c6e60665d53a334b66e4d635340151f403dfe57a64704c573dd4c03b873befb9
fetch https://bioconductor.org/packages/3.24/bioc/src/contrib/RBioFormats_1.14.0.tar.gz RBioFormats_1.14.0.tar.gz f9a6b7574976c5380f94fbd25df7123ca3f5d82597f7710f56b0544880e87c7d
tar -xzf RBioFormats_1.14.0.tar.gz
patch --batch --fuzz=0 --forward -p1 -d RBioFormats < /tmp/rbioformats-offline.patch
install -m 644 /tmp/rbioformats-offline.patch "$provenance/"
# Retain the corresponding patched source and its notices alongside the binary.
tar -czf "$provenance/RBioFormats_1.14.0-taffish-reader.tar.gz" RBioFormats
Rscript --vanilla /tmp/select-libraries.R "$scratch/packages" "$provenance/dependencies.tsv"
while IFS= read -r pkg; do
    if [[ "$pkg" != RBioFormats ]]; then cp -a "/usr/local/lib/R/site-library/$pkg" "$library/"; fi
done < "$scratch/packages"
R CMD INSTALL --no-test-load --library="$library" RBioFormats
chmod 644 "$jar_dir/bioformats_package-8.5.0.jar"
find "$library" -mindepth 2 -maxdepth 2 -type d -name include -print > "$provenance/build-only-headers-removed.txt"
while IFS= read -r headers; do rm -rf -- "$headers"; done < "$provenance/build-only-headers-removed.txt"
