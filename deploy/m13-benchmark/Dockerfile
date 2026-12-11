# The build context is a git archive of the candidate. The caller verifies
# that dependency inputs match the pinned agent image before reusing its env.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ARG M13_REVISION
ARG M13_SOURCE_TREE
LABEL org.opencontainers.image.revision=${M13_REVISION} \
      org.groktopus.benchmark.source-tree=${M13_SOURCE_TREE}

WORKDIR /benchmark
ENV GROKTOCRAWL_REVISION=${M13_REVISION} \
    PYTHONPATH=/benchmark/agent-svc:/benchmark

COPY agent-svc/agent/ agent-svc/agent/
COPY common/ common/
COPY scripts/m13_fixed_control.py scripts/m13_frozen_component_plan.py scripts/prepare_m13_work_order.py scripts/run_m13_claim_shadow.py \
     scripts/run_m13_deep_pair.py scripts/run_m13_provider_meter.py \
     scripts/serve_m13_candidate.py scripts/

CMD ["python", "-m", "scripts.serve_m13_candidate"]
