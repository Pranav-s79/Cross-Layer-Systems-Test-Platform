# The firmware, compiled, and a QEMU board to run it on.
FROM debian:trixie-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends gcc-arm-none-eabi && rm -rf /var/lib/apt/lists/*
WORKDIR /fw
COPY main.c link.ld ./
ARG DEFINES=
RUN arm-none-eabi-gcc -mcpu=cortex-m3 -mthumb -Os -Wall -Wextra -Werror -ffreestanding -nostdlib -T link.ld $DEFINES main.c -lgcc -o firmware.elf

FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends qemu-system-arm socat && rm -rf /var/lib/apt/lists/*
COPY --chmod=755 bench /usr/local/bin/bench
COPY --from=build /fw/firmware.elf /firmware.elf
USER 1000:1000
CMD ["qemu-system-arm", "-machine", "lm3s6965evb", "-kernel", "/firmware.elf", "-nographic", "-serial", "stdio", \
     "-monitor", "unix:/tmp/monitor,server,nowait", "-device", "tmp105,id=chamber,address=0x48,temperature=25000"]
