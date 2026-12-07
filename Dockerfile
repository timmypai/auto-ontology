# Local installation adapter; upstream application and /licenses are unmodified.
# NVIDIA Auto Ontology v1.3.0, Apache-2.0.
FROM nvcr.io/nvidia/auto-ontology-frontend:1.3.0@sha256:9ccfccdcc52d8b20c2e6b27ec5af481d40efef4938f79de505705e2c8ee42247
ARG DEVFLOW_SOURCE_SHA=unversioned
LABEL org.opencontainers.image.revision="${DEVFLOW_SOURCE_SHA}" \
      org.opencontainers.image.source="https://github.com/timmypai/auto-ontology" \
      org.opencontainers.image.description="Local-only adapter for NVIDIA Auto Ontology v1.3.0; application unchanged"
