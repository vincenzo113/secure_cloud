# syntax=docker/dockerfile:1
# Image "frontend": the static single-page app served by NGINX (unprivileged: uid 100, port 8080).
# Build context = repository root:
#   docker build -f frontend/Dockerfile -t secure-cloud/frontend:0.1.0 .
# The frontend has no build step: the image is "copy the files + start a web server". dev_server.py (standard
# library http.server, development only) is replaced by NGINX; the proxy of /api follows nginx/default.conf.

# Base image: plain Alpine + Alpine's nginx package, instead of nginxinc/nginx-unprivileged. Every tag of that
# image is still built on Alpine 3.24, where musl and busybox have fixable HIGH CVEs without a patched package, and
# it ships curl, libxslt, libxml2, expat and brotli (nginx modules not used here) with 14 critical + 38 high CVEs
# (reports/scout/before/frontend-*). Here: only nginx and its libraries, from a release with all fixes.
# Pin it by digest before the final scan.
ARG ALPINE_IMAGE=alpine:3.25
FROM ${ALPINE_IMAGE}
LABEL org.opencontainers.image.title="secure-cloud-frontend" \
      org.opencontainers.image.description="DARWIN Alzheimer classifier - web frontend" \
      org.opencontainers.image.version="0.1.0"

# apk upgrade: security fixes released after the base image was pushed. The package creates the unprivileged
# user nginx (uid 100, gid 101); its default site and html directory are removed.
RUN apk upgrade --no-cache \
 && apk add --no-cache nginx \
 && rm -rf /etc/nginx/http.d /var/lib/nginx/html \
 && mkdir -p /etc/nginx/conf.d /etc/nginx/snippets /usr/share/nginx/html

# configuration and content owned by root: NGINX (uid 100) reads them but cannot modify them
COPY --chown=root:root --chmod=0644 frontend/nginx/nginx.conf /etc/nginx/nginx.conf
COPY --chown=root:root --chmod=0644 frontend/nginx/default.conf /etc/nginx/conf.d/default.conf
COPY --chown=root:root --chmod=0644 frontend/nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY --chown=root:root frontend/index.html /usr/share/nginx/html/
COPY --chown=root:root frontend/css /usr/share/nginx/html/css
COPY --chown=root:root frontend/js /usr/share/nginx/html/js
RUN chmod -R a+rX,go-w /usr/share/nginx/html /etc/nginx \
 && nginx -t -e stderr \
 && rm -rf /tmp/*
USER 100:101

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/index.html"]

# NGINX in the foreground as PID 1, so it receives SIGTERM / SIGQUIT from Docker and Kubernetes.
# -e stderr: the error log is on stderr also before nginx.conf is read (the compiled-in path is not writable).
STOPSIGNAL SIGQUIT
CMD ["nginx", "-e", "stderr", "-g", "daemon off;"]
