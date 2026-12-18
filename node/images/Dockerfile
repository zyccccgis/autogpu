FROM nvidia/cuda:12.4.1-runtime-ubuntu22.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends openssh-server python3 python3-pip \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
    && useradd -m -s /bin/bash gpu && mkdir -p /run/sshd
COPY entrypoint.sh /usr/local/bin/autogpu-start
EXPOSE 22
ENTRYPOINT ["/bin/sh", "/usr/local/bin/autogpu-start"]
