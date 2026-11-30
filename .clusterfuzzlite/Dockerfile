# Build image for the ClusterFuzzLite fuzzers (see .github/workflows/clusterfuzzlite.yml).
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:52748f7b66a0634eb8a9560322d30f57cbc638fee6a791eb771ae1d488f06ddc
COPY . $SRC/romarr
WORKDIR $SRC/romarr
COPY .clusterfuzzlite/build.sh $SRC/
