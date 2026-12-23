# Firmware and lab instruments

The `device` adapter runs firmware on a bench: it builds and flashes it, watches its
console, sets lab instruments while it runs, and checks contracts on what the
device did. It only runs commands that the experiment names, so a new board, probe or
power supply needs no Python in CrossLayer.

- [Try it without hardware](#try-it-without-hardware)
- [Your own board](#your-own-board)
- [Instruments and safety](#instruments-and-safety)
- [Sharing a bench](#sharing-a-bench)
- [What has not been tried](#what-has-not-been-tried)

## Try it without hardware

`experiments/firmware` compiles a small thermal controller for a Cortex-M3 and runs it
on an emulated board (QEMU's `lm3s6965evb`) with a temperature sensor on its I2C bus. It
needs only Docker.

```sh
crosslayer suite experiments/firmware/suite.yaml --out runs      # about 40 s once the image is built
```

The firmware reads the sensor every 50 ms and must switch the heater off when it is too hot.

| Experiment | What happens on the bench | Result | Measured, in 3 runs |
|---|---|---|---|
| `baseline` | nothing, 25 degrees | PASS | readings at most 117 ms apart (limit 500 ms) |
| `hot` | the chamber goes to 70 degrees | PASS | heater off after 45 to 47 ms (limit 300 ms) |
| `slow_trip` | the same, with firmware that waits for 20 hot readings | `thermal.heater_off_in_time` fails | heater off after 895 to 917 ms |
| `supply_dip` | the supply dips and the board restarts | `thermal.boots_once` fails | 2 boots |
| `clock_hold` | the processor's clock stops for 1.5 s | `thermal.keeps_reporting` fails | 1,745 to 1,758 ms without a reading |

Measured on Windows 11 with Docker 29.4 (WSL 2), 8 logical cores, three suites at the same
time. `slow_trip` passes at 25 degrees: without the chamber nobody would notice the defect.

## Your own board

```yaml
adapter: device
parameters:
  files: [main/app.c, sdkconfig]              # what the firmware is made of; their hash goes into the bundle
  variables: {PORT: COM5}
  build: [[idf.py, build]]
  flash: [[esptool, --port, "{PORT}", write_flash, "0x10000", build/app.bin]]
  console: ["{python}", serial_console.py, "{PORT}", 115200]
  reset: [esptool, --port, "{PORT}", run]
  steps:
    - {name: boot, until: "app ready", timeout_s: 10}     # a console line, after the one the last `until` matched
    - {name: soak, wait_s: 30}
    - {name: power, command: ["{python}", meter.py], timeout_s: 10}
  stop: [["{python}", relay.py, "off"]]       # always run at the end
  sources:
    - {profile: console.yaml}                 # reads the console
    - {step: power, profile: meter.yaml}      # reads what a step's command printed
```

- **Commands are lists**, never a shell line, and run in the experiment's directory.
  `{PORT}` is replaced by a variable, `{python}` by the Python that runs CrossLayer, and
  `{run}` by a name that no other run has.
- **The console** is any program that prints what the device says, line by line, until
  it is stopped. With `pyserial` this is enough:

  ```python
  # serial_console.py PORT BAUD
  import serial, sys
  port = serial.Serial(sys.argv[1], int(sys.argv[2]))
  while True:
      print(port.readline().decode("utf-8", "replace").rstrip(), flush=True)
  ```

- **Each line is stamped when it arrives**, so logs of the device, the meter and the
  driver share one clock, that of the bench computer. The profile reads this first field
  as the timestamp ([log analysis](log-analysis.md)); keep the device's own clock as an attribute.
- A failing `build`, `flash`, `reset` or instrument makes the run an ERROR: there is nothing to
  judge. A failing step is a FAIL of `device.steps_succeed`, and a console that ends too
  early one of `device.console_stays`.

`{name: variable, params: {name: PORT, value: COM6}}` is a fault that runs the experiment
with another value, as `slow_trip` does to build a defect in.

## Instruments and safety

```yaml
  instruments:
    supply:
      set: ["{python}", psu.py, "{volts}"]
      restore: ["{python}", psu.py, "3.3"]
      limits: {volts: [2.6, 3.6]}
faults:
  - {name: instrument, params: {instrument: supply, set: {volts: 2.7}, after: boot, until: power}}
```

- **Limits.** Every value needs them, and one outside is refused before anything runs.
- **Restore.** Required. It runs before the first command, in case an earlier run was
  killed; before the step in `until`; and at the end, however the run ends: a failure,
  the timeout, Ctrl+C, a cancelled CI job, or a worker that is told to stop.
- **If it cannot be restored**, the second try included, the run is an ERROR that says
  which instrument to check. The other instruments and `stop` are still done.
- `starts_safe: true` is for an instrument that is part of an emulator and is gone with it.

Nothing on the computer can act after a power cut or `kill -9`. **Set the limits in the instrument
as well**, and do not let software be the only thing between a fault and a fire.

## Sharing a bench

Put experiments that need the same board in the [job queue](distributed.md) with a
resource. Only one job has it at a time, also when several people submit:

```yaml
experiments:
  - {id: sag, path: sag.yaml, resources: {board_a: 1}}
```

```sh
crosslayer worker --queue bench.sqlite --resource board_a=1     # on the computer that the board is connected to
```

## What has not been tried

**No physical board or instrument has been used.** The adapter is tested with a scripted board
and supply on Windows and Linux, and with the emulated board above. The commands for the
ESP32 are examples from its tools' documentation. Emulated time is not exact either: QEMU
runs instructions as fast as it can, so a timing result from it says nothing about the real chip's speed.
