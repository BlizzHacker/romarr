# Build image for the ClusterFuzzLite fuzzers (see .github/workflows/clusterfuzzlite.yml).
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:4b1ece46fb65c8cf16b8bcb5231bdc7b07f81f842efe9cc3fa9f451501b8e5d6
COPY romarr/ $SRC/romarr/romarr/
COPY fuzz/ $SRC/romarr/fuzz/
WORKDIR $SRC/romarr
COPY .clusterfuzzlite/build.sh $SRC/
