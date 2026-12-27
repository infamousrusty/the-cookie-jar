# Testing

```bash
pip install -r requirements-dev.txt -r bridge/requirements.txt -r sdr/requirements.txt
pytest sdr/tests --cov=cookie_jar_sdr --cov-fail-under=95
python scripts/export_sdr_schemas.py --check
```

The bridge's requirements are there for one test, which compares the formats that
the two share.

## 1. What is tested now

| Area | How |
| --- | --- |
| Records | Each is written and read back. Every field of every record is damaged with values of other kinds, and the class and the published JSON Schema must both refuse |
| Refusals | A refusal has a stable code and never repeats what was sent |
| Capabilities | Every setting outside a radio is refused; a record cannot contradict itself |
| Known radios | A valid record for each chip on each connection; their figures against a table copied from the sources; what no chip may claim |
| Frames | Read back as written; a reader that knows only the published layout finds every value; cut, damaged and random bytes |
| Ids and codes | Sorting, a clock that jumps back, codes that only grow in number |
| Boundaries | Imports by part, no transmit function, formats shared with the app |
| Pages | The tables of chips, frame fields and error codes say what the code says |

## 2. What follows

- **Without hardware**: a simulated radio makes signals with known content, so a
  result is compared with the truth and not with an earlier result. It can also fail
  on command: lost samples, late answers, a pulled plug.
- **With the real libraries**: librtlsdr with a stand-in stick, SoapySDR, and a
  SoapyRemote server in CI.
- **With real hardware**: one run for each radio, recorded in
  [HARDWARE_SUPPORT.md](HARDWARE_SUPPORT.md#4-runs-on-real-hardware).

A test that uses a stand-in never counts as a test of the real thing.
