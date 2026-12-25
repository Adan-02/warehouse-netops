# Developer-only test image. The dashboard and the original VMs do not depend on it.
FROM eclipse-mosquitto:2.0.22 AS mqtt
USER 0
RUN mkdir /mq && cp -L /usr/sbin/mosquitto /usr/bin/mosquitto_pub \
    /lib/ld-musl-x86_64.so.1 /usr/lib/libmosquitto.so.1 /usr/lib/libssl.so.3 \
    /usr/lib/libcrypto.so.3 /usr/lib/libwebsockets.so.19 /mq/

FROM warehouse-vm-tools:20261119
RUN printf '%s\n' 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://deb.debian.org/debian trixie main' >/tmp/test.list \
    && export DEBIAN_FRONTEND=noninteractive \
    && apt-get -o Dir::Etc::sourcelist=/tmp/test.list -o Dir::Etc::sourceparts=- update \
    && apt-get -o Dir::Etc::sourcelist=/tmp/test.list -o Dir::Etc::sourceparts=- \
       install -y --no-upgrade --no-install-recommends qemu-system-x86
COPY --from=mqtt /mq /mq
ENTRYPOINT ["sh", "/router/tests/openwrt/run.sh"]
