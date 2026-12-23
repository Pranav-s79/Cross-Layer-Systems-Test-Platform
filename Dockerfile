# CrossLayer with Icarus Verilog, for `crosslayer sandbox`, workers and the service (docs/security.md).
FROM python:3.13-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends iverilog openssh-client && rm -rf /var/lib/apt/lists/*
COPY . /src
RUN pip install --no-cache-dir /src && rm -rf /src
USER 1000:1000
ENTRYPOINT ["crosslayer"]
