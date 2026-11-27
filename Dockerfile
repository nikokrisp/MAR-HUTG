FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
ENV JAVA_HOME=/usr/lib/jvm/java-11-openjdk-amd64
ENV PATH="${JAVA_HOME}/bin:${PATH}"

RUN apt-get update && apt-get install -y \
    openjdk-11-jdk \
    maven \
    python3 \
    python3-pip \
    python3-venv \
    git \
    unzip \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace/app

COPY requirements.txt /workspace/app/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /workspace/app/requirements.txt

CMD ["/bin/bash"]
