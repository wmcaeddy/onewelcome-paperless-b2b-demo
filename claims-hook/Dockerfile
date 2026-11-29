FROM ghcr.io/paperless-ngx/paperless-ngx:3.3.1

USER root

RUN apt-get update && \
    apt-get install -y --no-install-recommends redis-server && \
    rm -rf /var/lib/apt/lists/*

COPY app.py provision.py autoshare.py /opt/claims-hook/
COPY asgi_wrapper.py /usr/src/paperless/src/paperless/asgi.py

RUN sed -i '/echo "\${log_prefix} paperless-ngx docker container starting..."/a redis-server --daemonize yes --bind 127.0.0.1 --protected-mode no --save "" --appendonly no' /etc/s6-overlay/s6-rc.d/init-start/run && \
    mkdir -p /custom-cont-init.d && \
    printf '#!/usr/bin/env bash\necho "[custom-init] Starting claims-hook on port 8080..."\nPORT=8080 python3 -u /opt/claims-hook/app.py &\n' > /custom-cont-init.d/10-claims-hook.sh && \
    chmod +x /custom-cont-init.d/10-claims-hook.sh
