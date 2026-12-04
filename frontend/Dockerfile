# syntax=docker/dockerfile:1
# Image "frontend": the static single-page app served by NGINX (unprivileged: uid 101, port 8080).
# Build context = repository root:
#   docker build -f frontend/Dockerfile -t secure-cloud/frontend:0.1.0 .
# The frontend has no build step: the image is "copy the files + start a web server". dev_server.py (standard
# library http.server, development only) is replaced by NGINX; the proxy of /api follows nginx/default.conf.

ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:stable-alpine
FROM ${NGINX_IMAGE}
LABEL org.opencontainers.image.title="secure-cloud-frontend" \
      org.opencontainers.image.description="DARWIN Alzheimer classifier - web frontend" \
      org.opencontainers.image.version="0.1.0"

# configuration and content owned by root: NGINX (uid 101) reads them but cannot modify them
USER root
RUN rm -f /usr/share/nginx/html/*
COPY --chown=root:root --chmod=0644 frontend/nginx/default.conf /etc/nginx/conf.d/default.conf
COPY --chown=root:root --chmod=0644 frontend/nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY --chown=root:root frontend/index.html /usr/share/nginx/html/
COPY --chown=root:root frontend/css /usr/share/nginx/html/css
COPY --chown=root:root frontend/js /usr/share/nginx/html/js
RUN chmod -R a+rX,go-w /usr/share/nginx/html /etc/nginx/snippets
USER 101

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/index.html"]

# Inherited from the base image, written here to make it explicit: NGINX in the foreground (PID 1 behind the
# base image's entrypoint), so it receives SIGTERM / SIGQUIT from Docker and Kubernetes.
CMD ["nginx", "-g", "daemon off;"]
