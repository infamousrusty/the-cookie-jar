# HA add-on image: reuse the bridge package on top of the HA base image.
ARG BUILD_FROM
FROM ${BUILD_FROM}

RUN apk add --no-cache python3 py3-pip

WORKDIR /app
COPY rootfs/requirements.txt .
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt
COPY rootfs/biscuit_bridge/ ./biscuit_bridge/
COPY run.sh /run.sh
RUN chmod +x /run.sh

CMD ["/run.sh"]
