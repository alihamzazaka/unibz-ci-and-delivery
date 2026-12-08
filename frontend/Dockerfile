# Frontend: the single-page web application, served by nginx (non-root, port 8080).
FROM cgr.dev/chainguard/nginx:latest
COPY default.conf /etc/nginx/conf.d/nginx.default.conf
COPY index.html /usr/share/nginx/html/index.html
EXPOSE 8080
