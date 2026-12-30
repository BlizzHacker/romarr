# Build image for the ClusterFuzzLite fuzzers (see .github/workflows/clusterfuzzlite.yml).
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:41fc29dfffff39ad900d784f24371df5cce64ccf4c6711f671be3a28bb46ec08
# The OSS-Fuzz compiler bootstrap needs root for kernel setup and ownership.
# Its supported BUILD_UID setting drops privileges before running build.sh.
ENV BUILD_UID=10001
COPY romarr/ $SRC/romarr/romarr/
COPY fuzz/ $SRC/romarr/fuzz/
WORKDIR $SRC/romarr
COPY .clusterfuzzlite/build.sh $SRC/
