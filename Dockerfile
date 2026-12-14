# Local installation adapter; upstream application and /licenses are unmodified.
# NVIDIA Auto Ontology v1.4.0, Apache-2.0.
FROM nvcr.io/nvidia/auto-ontology-frontend:1.4.0@sha256:87f3213516b3d77928136523ee92afe1044567ffae0e8573efc894e6f7e494dc
ARG DEVFLOW_SOURCE_SHA=unversioned
LABEL org.opencontainers.image.revision="${DEVFLOW_SOURCE_SHA}" \
      org.opencontainers.image.source="https://github.com/timmypai/auto-ontology" \
      org.opencontainers.image.description="Local-only adapter for NVIDIA Auto Ontology v1.4.0; application unchanged"
