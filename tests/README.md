# Offline grouping tests

Run from the pywam repository root with Python 3.13 or newer. Tested on 3.13.5.
The pytest configuration loads the checkout directly from src. Only dependency
installation needs internet access when packages are unavailable locally.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r tests/requirements.txt
.venv/bin/python -B -m pytest -q
```

On hosts missing ensurepip, replace the environment creation step with these
commands to bootstrap pip inside the environment without system packages.

```sh
python3 -m venv --without-pip .venv
curl -fsSL https://bootstrap.pypa.io/get-pip.py -o .venv/get-pip.py
.venv/bin/python .venv/get-pip.py
```

For verbose case names, asyncio debugging and strict warnings, run
`.venv/bin/python -B -X dev -m pytest -W error -v tests/test_grouping_handshake.py`.

## Interpreting results

The tests use synthetic ApiResponse objects, finite mock queues and mocked
transport calls. The timeout test checks the requested 15-second deadline
and forces immediate expiry. No sleeps, live speakers or HA are required.

Cases named test_characterize record limitations at 02474aa. Wrong group
names, a replay delivered during a subsequent request and ordinary negative
responses currently match. Revisit those assertions if matching policy changes.
The replay case models delivery and does not establish real network behavior.

The slave factory leaves expected_response empty. Its request returns after
writing without awaiting a speaker reply. A completed group call therefore
shows command progression only. The handshake module does not validate XML parsing,
listener timing, eventual topology or audible playback.

## Reported topology

Run `.venv/bin/python -B -m pytest -v tests/test_group_topology.py` for the
topology cases alone. The full commands above without a file path run both
modules. The original handshake module starts with decoded objects. The
topology module feeds synthetic UIC XML through api_decode and the real
event receiver. It models message order directly, without wall-clock delays.
Transport and command replies are mocked. The tests bypass HTTP framing,
listener scheduling and actual firmware.

At baseline 847f894, seven regression cases covered master and slave updates, five speakers,
Ungroup, expansion, partial removal and duplicates. Seven characterization
cases recorded silent members, contradictory reports, equal-size roster
changes, late messages and missing final confirmation at f5a52e5. A passing
characterization means the limitation was reproduced. Revisit those cases
if the state model changes.

## Master-reported roster

The same-size roster characterization is now a regression test. It requires
a subscriber update when only member identities change. The other six
characterization cases still document unresolved limitations. Roster cases
also cover single and multiple entries, count disagreement, absent or invalid
fields, immutable snapshots, duplicate notifications and role changes.

`speaker.attribute.group_roster` contains immutable members with `.ip` and
`.mac`. A zero count without entries yields `()`. Missing or unusable membership
is `None`. Compare `reported_slave_count` independently with the roster length.
These are reports from one speaker and may be stale.
