# Independent CLI-only live-candidate image. No fixture, web server, token or commercial DB.
ARG WORDPRESS_FPM_IMAGE=wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5
ARG WORDPRESS_CLI_IMAGE=wordpress:cli-php8.3@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029
FROM ${WORDPRESS_FPM_IMAGE} AS wordpress-core
FROM ${WORDPRESS_CLI_IMAGE}
USER root
WORKDIR /opt/bakata
COPY --from=wordpress-core /usr/src/wordpress/ /opt/bakata/wp/
COPY plugins/ /opt/bakata/wp/wp-content/plugins/
COPY live-catalog-bootstrap.php /opt/bakata/wp/wp-content/mu-plugins/bakata-live-catalog.php
COPY live-wp-config.php /opt/bakata/wp/wp-config.php
COPY live-catalog-http-gate.php live-catalog-entry.php live-catalog-page.php live-catalog-credential.php live-catalog-proxy.php catalog-egress-policy.php dropify-capture-page.php run-live.sh /opt/bakata/
RUN php -r 'if(PHP_MAJOR_VERSION!==8 || PHP_MINOR_VERSION!==3 || !class_exists("SQLite3") || !class_exists("mysqli")) exit(1);' \
    && chmod 0555 /opt/bakata/run-live.sh && chmod -R a+rX /opt/bakata/wp \
    && mkdir -p /run/bakata-pilot /run/bakata-private /run/bakata-proxy-client && chmod 1777 /tmp
ENV HOME=/tmp WP_CLI_CACHE_DIR=/tmp/wp-cli-cache
USER 33:33
ENTRYPOINT ["/bin/sh","/opt/bakata/run-live.sh"]
