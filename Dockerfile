# One image for the device agent, the controller and the artifact server.
FROM python:3.12-slim

# iproute2 gives us `tc` for the flaky-network drills (needs NET_ADMIN + root).
RUN apt-get update \
 && apt-get install -y --no-install-recommends iproute2 \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir pyyaml==6.0.2 \
 && useradd --system --uid 10001 --home /var/lib/edge-agent edge \
 && mkdir -p /var/lib/edge-agent \
 && chown edge /var/lib/edge-agent

WORKDIR /app
COPY edgefleet/ edgefleet/
USER edge
EXPOSE 8080
CMD ["python", "-m", "edgefleet.agent"]
