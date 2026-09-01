# What this fork adds

Upstream: https://github.com/agilexrobotics/pyAgxArm (LGPL-3.0-only)

`master` here is an untouched mirror of upstream. Everything specific to the
Nero rig lives on the `nero` branch as a single commit, so it rebases cleanly
onto each new upstream release.

## The delta: a `nero_tcp` CAN interface

The arms on this rig are not always on the host's own USB bus. On the edge
deployment they hang off a gateway box, and the CAN frames reach them over TCP
rather than through a local adapter. python-can has no interface for that, so
this fork adds one:

- `pyAgxArm/protocols/can_protocol/comms/nero_tcp_bus.py` — `NeroTcpBus`, a
  `can.BusABC`-shaped bus that carries frames over a TCP socket to the
  gateway's per-arm port.
- `pyAgxArm/protocols/can_protocol/comms/can_comm.py` — recognises
  `interface="nero_tcp"` and routes construction to `NeroTcpBus`. Adds the
  three config keys it needs (`host`, `port`, `connect_timeout`); every other
  interface takes the unchanged python-can path.

Nothing else in the SDK is modified, and no upstream file is deleted.

## Version

`__version__` is `1.0.0+nero.1` — upstream's 1.0.0 plus a PEP 440 local
identifier, so it still satisfies `pyAgxArm>=1.0` while being identifiable at
runtime.

## Installing

```sh
pip install "git+https://github.com/Procedural-Robotics/pyAgxArm.git@nero"
```

The `@nero` ref matters: the default branch deliberately has none of this.
