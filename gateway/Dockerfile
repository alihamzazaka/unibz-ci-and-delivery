# API gateway (nginx). The unprivileged image runs as a non-root user and listens on 8080;
# its "-otel" variant contains nginx's OpenTelemetry module, used for tracing (nginx.conf).
FROM nginxinc/nginx-unprivileged:1.31-alpine-otel
COPY nginx.conf /etc/nginx/nginx.conf
COPY default.conf /etc/nginx/conf.d/default.conf
EXPOSE 8080
