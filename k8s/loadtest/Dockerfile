# wrk for the stress test. Never deployed in the cluster: it runs on the host side, as a client.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends wrk && rm -rf /var/lib/apt/lists/*
USER 65534:65534
ENTRYPOINT ["wrk"]
