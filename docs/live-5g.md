# Live 5G network

`experiments/live-5g` runs a real 5G core (Open5GS 2.8.0) with a simulated base
station and phone (UERANSIM 3.3.0) in 14 containers. The phone registers, gets a
session and moves traffic. Then one part is broken on purpose, and the contracts
have to notice.

```sh
crosslayer suite experiments/live-5g/suite.yaml --out runs       # everything, about 5 minutes
crosslayer run experiments/live-5g/baseline.yaml --out runs      # one run, about 25 s
crosslayer run experiments/live-5g/baseline.yaml --dry-run       # check the setup, start nothing
```

You need Docker with Linux containers, whose kernel has SCTP and TUN (Docker
Desktop's does), and about 2 GB for the three images. Every run starts its own
network and removes it afterwards, also after a failure or Ctrl-C.

**What is real:** the core network functions, their protocols and databases.
**What is not:** the radio. UERANSIM carries it over UDP, so there is no
physical layer, fading or scheduler. "Radio" faults below are packet loss and
delay on that link.

## What is checked

| Contract | Passes when |
|---|---|
| `live5g.n2_setup` | the AMF accepts the gNB within 1 s |
| `live5g.subscriber_authenticated` | the phone and the core agree on the key |
| `live5g.registration_accepted` | registration takes at most 1 s |
| `live5g.session_request_routed` | the AMF finds an SMF for every session request |
| `live5g.session_allocated` | the SMF answers with an address within 1 s |
| `live5g.session_installed` | the gNB installs the session within 500 ms |
| `live5g.no_packet_loss` | ping loses at most 1 % |
| `live5g.round_trip_time` | the 95th percentile round trip is at most 25 ms |
| `live5g.throughput` | at least 10 Mbit/s, uplink and downlink |
| `compose.steps_succeed`, `compose.no_container_crash` | every step worked and no container died |

## Faults and results

Measured on Windows 11 with Docker 29.4 (WSL 2), 8 logical cores. The clean
run passes all 11 contracts and every fault fails the contract it should.

| Experiment | What is broken | Contracts that fail | Measured (clean run) |
|---|---|---|---|
| `smf_outage` | the SMF is frozen before the phone starts | `session_request_routed`, `session_allocated`, `steps_succeed` | 8 session requests unanswered |
| `wrong_key` | the phone has another key | `subscriber_authenticated`, `registration_accepted`, `steps_succeed` | never registered |
| `slow_udm` | the UDM answers 300 ms late | `registration_accepted`, `session_allocated` | registered after 4.29 s (0.05 s) |
| `radio_loss` | the phone's link loses 10 % of its packets | `no_packet_loss`, `throughput` | 1.13 Mbit/s (142 Mbit/s) |
| `slow_radio` | the gNB answers 30 ms late | `round_trip_time` | 66.5 ms (2.8 ms) |
| `upf_congested` | the UPF sends at most 4 Mbit/s | `throughput` | 3.49 Mbit/s down |
| `upf_starved` | the UPF gets 1 % of one CPU | `throughput` | 2.79 Mbit/s |
| `upf_crash` | the UPF is killed after the ping | `steps_succeed`, `no_container_crash` | exit code 137 |

Contracts whose evidence never appeared are INCONCLUSIVE, not PASS: without a
session there is no ping, so `round_trip_time` cannot be judged.

An earlier version measured only the uplink and reported PASS for
`upf_congested`, whose fault slows only the downlink. Each fault entry of the
suite therefore names the contract that has to catch it (`expect_contracts`);
failing for another reason fails the suite.

## Your own system

The `compose` adapter runs any Compose file. It needs log profiles
([log analysis](log-analysis.md#profile)), no Python:

```yaml
adapter: compose
timeout_s: 120
parameters:
  compose_file: compose.yaml
  tools_image: gradiant/ueransim:3.3.0            # any image with `tc`; only netem needs it
  variables: {RELEASE: "1.4"}                     # ${RELEASE} in the compose file
  ready:                                          # wait for these lines before the first step
    - {service: gnb, log: NG Setup procedure is successful, timeout_s: 60}
  steps:
    - {name: attach, start: ue, until: TUN interface.* is up, timeout_s: 15}
    - {name: ping, service: ue, command: [ping, -c, 50, 10.45.0.1], timeout_s: 20}
  sources:                                        # which profile reads which log
    - {service: gnb, profile: ueransim_gnb, unmatched: ignore}
    - {step: ping, profile: ping.yaml}
faults:
  - {name: netem, params: {service: ue, loss_pct: 10, after: attach}}
contracts: [contracts.yaml]
```

A step either starts a service that is held back until then (`start`), or runs a
command in a running one (`service` and `command`). Every service is a subsystem
of the same name.

| Fault | Parameters |
|---|---|
| `netem` | `delay_ms`, `jitter_ms`, `loss_pct`, `rate_kbit`, `interface`: applies to what the service **sends** |
| `cpu_limit` | `cpus`, for example `0.1` |
| `pause` | freezes the service |
| `kill` | lifting the fault starts it again |
| `variable` | `name`, `value`: another value for a variable of the compose file |

Every fault except `variable` takes `service`, `after` (a step's name, or `ready`,
the default) and `until` (a later step; default: the end of the run).

The bundle keeps every container's log, each step's output, the steps and
container events with their times, and the image ids.
