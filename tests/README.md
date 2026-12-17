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
shows command progression only. The suite does not validate wire parsing,
listener timing, eventual topology or audible playback.
