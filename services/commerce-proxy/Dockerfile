FROM python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN apt-get update \
 && apt-get install -y --no-install-recommends squid-openssl=6.13-2+deb13u4 unbound=1.26.2-0+deb13u1 nftables=1.1.3-1 python3-dnspython=2.7.0-1+deb13u1 openssl=3.5.10-1~deb13u1 \
 && dpkg-query -W > /opt-packages.lock \
 && rm -rf /var/lib/apt/lists/*
COPY gateway.py /opt/commerce/gateway.py
COPY squid.conf /etc/commerce/squid.conf
COPY unbound.conf /etc/commerce/unbound.conf
ENV PATH=/usr/sbin:/usr/bin:/sbin:/bin
ENTRYPOINT ["/usr/bin/python3", "/opt/commerce/gateway.py"]
