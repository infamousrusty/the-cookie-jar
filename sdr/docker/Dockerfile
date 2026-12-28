# The images of the SDR platform. The build context is the folder above, sdr/:
#
#   docker compose --file sdr/compose.yaml build
#
# The console shares two files with the app. They come from its folder, which is a second
# build context, named "app" (compose.yaml).
#
# Four images come out of it. "agent" has the radio libraries and nothing else that
# the others need. "service" runs the controller, the api, the signal processing and, on a
# machine that has joined a platform elsewhere, the way to it (compose.node.yaml).
# "decoders" has the programs that decode, and nothing that could reach a radio or the
# database. "web" is the web server in front. Every service has a user of its own, whose number
# is in cookie_jar_sdr/link/sockets.py: the kernel tells a service by it who calls.
#
# The base images are fixed by digest, the Python packages by the hashes in the .txt
# files (scripts/lock_sdr.sh), and what is in C by commit (native/sources.txt and
# native/decoders.txt).
# Nothing is installed from a distribution, so a rebuild is the same build.

FROM python:3.13.18-trixie@sha256:c755b9da2bbf247d2ee0b9ea65436657f28b6e16fe086a8f5a3db99eea1d46de AS native
COPY docker/build.txt /src/
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
    --only-binary=:all: --require-hashes -r /src/build.txt
COPY native/ /src/native/
# What is needed to run, and the exact sources with their licences: librtlsdr is under
# the GPL, and whoever passes the image on has to pass them on as well (ADR 0057).
RUN /src/native/build.sh /opt/sdr /tmp/work \
  && mkdir -p /out/opt/sdr/lib /out/opt/sdr/share \
  && cp -a /opt/sdr/lib/*.so.* /opt/sdr/lib/SoapySDR /out/opt/sdr/lib/ \
  && cp -a /opt/sdr/share/sources /out/opt/sdr/share/ \
  && find /out/opt/sdr/lib -type f -exec strip --strip-unneeded {} +

FROM python:3.13.18-trixie@sha256:c755b9da2bbf247d2ee0b9ea65436657f28b6e16fe086a8f5a3db99eea1d46de AS programs
COPY docker/build.txt /src/
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
    --only-binary=:all: --require-hashes -r /src/build.txt
COPY native/fetch.sh native/build-decoders.sh native/decoders.txt /src/native/
RUN /src/native/build-decoders.sh /opt/sdr /tmp/work \
  && strip --strip-unneeded /opt/sdr/bin/*

# --require-hashes  the same bytes on every build, or no build
# --isolated        no other index than the one named here
# --only-binary     no package runs a script of its own while the image is built
FROM python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS packages
COPY docker/agent.txt docker/service.txt docker/mqtt.txt /src/
RUN for name in agent service mqtt; do \
      pip install --isolated --no-cache-dir --disable-pip-version-check \
        --root-user-action=ignore --index-url https://pypi.org/simple \
        --only-binary=:all: --require-hashes --target "/out/${name}" -r "/src/${name}.txt" \
      || exit 1; \
    done

FROM python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base
# A running service installs nothing.
RUN python -m pip uninstall --yes --quiet --root-user-action=ignore pip \
  && rm -rf /usr/local/lib/python3.13/ensurepip
COPY cookie_jar_sdr/ /opt/sdr/app/cookie_jar_sdr/
COPY docker/sdrctl /usr/local/bin/sdrctl
ENV PYTHONPATH=/opt/sdr/app:/opt/sdr/packages \
    PYTHONSAFEPATH=1 \
    PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.source="https://github.com/infamousrusty/the-cookie-jar"

FROM base AS agent
COPY --from=native /out/opt/sdr/ /opt/sdr/
COPY --from=packages /out/agent/ /opt/sdr/packages/
RUN python -m compileall -q /opt/sdr/app /opt/sdr/packages
ENV SDR_NATIVE_DIR=/opt/sdr/lib
LABEL org.opencontainers.image.title="The Cookie Jar SDR platform, agent" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"
USER 7104:7104
CMD ["python", "-m", "cookie_jar_sdr.agent"]

FROM base AS decoders
COPY --from=programs /opt/sdr/ /opt/sdr/
# The same two packages as the agent.
COPY --from=packages /out/agent/ /opt/sdr/packages/
RUN python -m compileall -q /opt/sdr/app /opt/sdr/packages
ENV PATH=/opt/sdr/bin:/usr/local/bin:/usr/bin:/bin \
    SDR_VERSIONS=/opt/sdr/share/sources/decoders.txt
LABEL org.opencontainers.image.title="The Cookie Jar SDR platform, decoders" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"
USER 7110:7110
CMD ["python", "-m", "cookie_jar_sdr.decoders"]

# It has the network, and with it one library more than any other service.
FROM base AS mqtt
COPY --from=packages /out/mqtt/ /opt/sdr/packages/
RUN python -m compileall -q /opt/sdr/app /opt/sdr/packages
LABEL org.opencontainers.image.title="The Cookie Jar SDR platform, mqtt" \
      org.opencontainers.image.licenses="Apache-2.0"
USER 7116:7116
CMD ["python", "-m", "cookie_jar_sdr.mqtt"]

# Nothing is in here. The second build context takes its place.
FROM scratch AS app

FROM base AS service
COPY --from=packages /out/service/ /opt/sdr/packages/
COPY console/ /opt/sdr/console/
COPY --from=app app.css ui.js /opt/sdr/console/
# An empty volume that is put at one of these folders gets its owner.
RUN python -m compileall -q /opt/sdr/app /opt/sdr/packages \
  && install -d -o 7102 -g 7102 -m 0700 /var/lib/sdr \
  && install -d -o 7108 -g 7108 -m 0700 /var/lib/sdr-node
# Without this NumPy starts a thread for each core of the machine that has nothing to do.
ENV OPENBLAS_NUM_THREADS=1 \
    SDR_CONSOLE=/opt/sdr/console
LABEL org.opencontainers.image.title="The Cookie Jar SDR platform, services" \
      org.opencontainers.image.licenses="Apache-2.0"
USER 7102:7102
CMD ["python", "-m", "cookie_jar_sdr.controller"]

FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 AS web
# The program may listen on ports below 1024, by a right of the file. Nobody gives a
# container this right here, and then the kernel would not start it at all.
RUN setcap -r /usr/bin/caddy
COPY docker/Caddyfile /etc/caddy/Caddyfile
LABEL org.opencontainers.image.source="https://github.com/infamousrusty/the-cookie-jar" \
      org.opencontainers.image.title="The Cookie Jar SDR platform, web" \
      org.opencontainers.image.licenses="Apache-2.0"
USER 7100:7100
