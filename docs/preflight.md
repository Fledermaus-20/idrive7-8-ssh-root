# Preflight and offline restore planning

**Do not rely on a snapshot as your recovery method.** Use only your own
vehicle or an explicitly authorized test unit. The commands on this page
never start a flash, change diagnostic sessions, enable SSH or install software.
The project's existing programming and SSH actions remain separate.

## What works

| Capability | Status | Evidence and limits |
| --- | --- | --- |
| ENET discovery, SVK and identity | Existing, reused | The supported BTLD filter remains in place. A matching BTLD alone cannot identify a compatible coding version. |
| Read-only capture | Experimental on hardware | One real snapshot and paired NCD checked offline, plus simulated gateway tests. No general ID7 or ID8 coverage claim. |
| File verification and comparison | Implemented offline | Detects inconsistent evidence, damage and observed DID differences. Completeness of BMW coding remains unknown. |
| BimmerCode NCD inspection and export | Experimental, offline | One paired snapshot reproduced the complete 7,403-byte reference file. Export accepts one observed layout only. |
| MGU Store and Maps on cluster | Offline dependency report | Reads local source manifests. No packages, patches or installation. |
| CAFD assignment, VO coding, writing and functional recovery | Unavailable | No validated write path or permission to write. |

## Run from source

Use Python 3.9+ for the host OS and architecture. Run from a writable checkout.
On macOS use a native arm64 or x86_64 Python, on Linux use Python 3 with
Tk for the GUI, and on Windows use Python 3 with Tcl/Tk. Substitute `python3`
or `py -3` for `python` as appropriate. Install the existing Python dependency
with `python -m pip install -r requirements.txt`. Preflight requires no
proprietary diagnostic program or SSH client.

1. For acquisition only, connect the authorized unit over wired ENET.
   Run `python ssh_enable.py preflight` or click **Save snapshot** under
   **Preflight / ENET** at the top of the main window in `python gui.py`. Automatic discovery stops on multiple
   responses. Supply `--gateway ADDRESS` to select one explicitly. An optional
   `--vin VIN` must match the MGU. Inspect the reported SVK.
2. Keep the **whole folder** printed by the tool. A full pass over both
   ranges takes time. Expect many minutes for 8,448 range reads plus identity
   checks. An interrupted or failed run is unusable as a verified source.
3. Disconnect the vehicle. Use local paths in place of BEFORE and AFTER.
   In the same row, **Backup report…** and **Compare snapshots…** open
   local folder pickers. Only **Save snapshot** connects to the vehicle.

```sh
python ssh_enable.py verify-backup --backup "BEFORE"
python ssh_enable.py restore-plan --backup "BEFORE" --dry-run
python ssh_enable.py restore-plan --backup "BEFORE" --target "AFTER"
```

The planner always runs offline, including without the optional `--dry-run`.
It prints JSON with the source SVK, CAFD, block count and blockers. With a
target, it also compares VIN, raw SVK, CAFD and the sets and bytes of coding
DIDs. `missing`, `additional` and `changed` are relative to BEFORE. These are
observations only, including when identity differs. A structurally consistent
but unverified target can help diagnose a lost CAFD. Check `target_verified`
and `blockers`. Only a verified source is accepted. `same_cafd_revision` compares
the exact CAFD identifier and revision for verified snapshots with the same VIN.
It is null when the target is absent, unverified or belongs to a different
VIN. Even a match cannot establish compatibility with changed firmware or I-Step. No command list or write
payload is generated. **`can_restore` is always false**, even with zero differences.

Exit 0 means the snapshot verified or the requested report was generated.
Exit 1 indicates a failed operation, exit 2 a CLI usage error. Planning
success says nothing about a vehicle's readiness. Offline commands bypass
vehicle discovery, CLI diagnostic traces and the SSH tool instance.

## Vehicle evidence

**Save snapshot** opens a report after the files pass the read-back check.
**Backup report…** rechecks a saved folder, including its SHA-256 manifest.
Missing or corrupt files stop the report and show an error in the log. A
consistent folder with failed scan checks displays the reasons in the report.
Green checks apply only to the named checks. Older schema 2 backups show
missing gateway data. The tool cannot reconstruct it from the CAFD or VIN.

After both coding passes, Preflight requests the physical gateway VIN
(`0x10`, DID `F190`). A different valid VIN fails verification. An unavailable
VIN skips all three additional reads. Only on a match does the tool use
ReadDataByIdentifier (`0x22`) for these VCM records. Failed or unsupported
reads are recorded as null. They leave the MGU scan result intact.

| Record | Saved evidence | Offline interpretation |
| --- | --- | --- |
| `100B` | I-Step bytes | Experimental current, previous and factory levels in record order. Only one to three whole 8-byte records with plausible series, year, month and patch are displayed. Other layouts stay raw. |
| `3F06` | Vehicle order (FA/VO) bytes | Size and raw differences. Binary option decoding remains unverified. |
| `3F07` | Gateway ECU list | Tentative configured addresses only when the two-byte count matches the number of unique address bytes. This cannot prove presence, communication or software versions. No other ECUs are queried. |
| MGU `F101` | Head-unit SVK | Recognized MGU components only. A complete vehicle SVT remains unverified. |

These are experimental reads for ID7/ID8. See the [MGU read-only example](https://gist.github.com/AleksanderKubiak/1d8e280a9b07b10199057503db72f728),
[gateway DID reference](https://github.com/HadiCherkaoui/klartext/blob/c711b2003aa8e1dafc2cfa7cc143840dee72d416/docs/protocol-reference.md),
[binary I-Step records](https://github.com/HadiCherkaoui/klartext/blob/c711b2003aa8e1dafc2cfa7cc143840dee72d416/crates/client/src/client.rs#L668-L693)
and [provisional address layout](https://github.com/HadiCherkaoui/klartext/blob/c711b2003aa8e1dafc2cfa7cc143840dee72d416/crates/uds/src/identity.rs).
The capture evidence for record order comes from another vehicle platform.
The tests here use a simulated gateway.

**Compare snapshots…** distinguishes a changed CAFD identifier from a changed
revision. It flags a different vehicle or unverified target separately. It
reports HWEL, BTLD, SWFL and raw SVK differences, changes to available
experimental current I-Steps and byte differences in FA and ECU lists.
Missing values cannot establish equality. A changed raw FA does not identify
which options changed. No compatibility or write approval follows from a match.

### Optional local XML references

In a single backup report choose **Open FA XML…** or **Open SVT XML…**.
Use authorized, actual-state exports from the same time and vehicle.
The report keeps them separate from the snapshot. They are read for this
view only and never update the files, verification flags or comparison.
The CLI prints a JSON report to stdout and verification status to stderr.
Both XML arguments are optional.

```sh
python ssh_enable.py verify-backup --backup "BEFORE" --fa-xml "FA.xml" --svt-xml "SVT_ist.xml"
```

* [FA format](https://github.com/Viaszx/BMW_StandardFA/blob/607946c9052da0341496499bcfa8f5be8b8651ff/src/FAParseXml.cs)
  supports a single BMW `fa` or `faList/id/fa` with a header, standardFA
  vehicle fields, SA equipment codes and optional E/HO codes.
* [SVT example](https://github.com/LeonB1ham/svt-psdzdata-export/blob/ed31ae6f4a62f3e264063f96a8c0859849ac22be/demo/sample-svt-ist.xml)
  uses `svt/standardSVT/ecu`, a single decimal physicalOffset per ECU and
  standardSVK part identifications. Addresses are shown in hex. Missing
  software entries remain missing.
* Both require the corresponding BMW 2005 psdz.data namespace, UTF-8,
  at most 4 MiB and no DTD. A conflicting header `vinLong` is rejected.
  A missing VIN is marked unavailable. Even a matching VIN cannot prove
  authenticity, freshness or whether the XML describes actual or planned state.
  Keep the original XML and CLI output private.

## Inspect a BimmerCode export

Under **Offline / BimmerCode** in the main window, click **Inspect NCD…**
to select a local file or **Compare NCD…** to also select a verified
schema 2 directory.
Use exports from the same vehicle and coding state. See the
[BimmerCode backup guide](https://bimmercode.app/manual/).

```sh
python ssh_enable.py inspect-ncd --ncd "file.ncd"
python ssh_enable.py inspect-ncd --ncd "file.ncd" --backup "BEFORE"
```

This reader handles the observed [Motorola S-record](https://cscie93.dce.harvard.edu/spring2026/srecord.html)
layout only. It checks lengths, checksums and the final S5 count. It interprets
the seven S0 payload bytes as a four-byte CAFD ID and three revision bytes.
It groups S2 data by the upper two address bytes in the Preflight range and
requires consecutive offsets from zero within each group. Other layouts
may be valid exports but are unsupported. The report includes a SHA-256
fingerprint, counts and the header identity. No coding values are printed.

The optional comparison requires the same CAFD revision. It **assumes**
each address prefix corresponds to a DID and compares the grouped bytes
without conversion. `identical` counts equal groups. `changed`, `only_ncd`
and `only_snapshot` list candidate identifiers. This mapping matched all 23 groups in one real pair. A matching header does not establish vehicle
identity. Valid records cannot establish that all expected groups are present,
that the snapshot captures all settings or that either file can be restored.
No BimmerUtility format compatibility has been verified.

## Experimental NCD export

**Save snapshot** and **Backup report…** run an **NCD self-check** in memory.
The tool generates the candidate NCD and compares its decoded blocks to the
snapshot. This needs no reference NCD or external application. No file is
created by the check. The single-snapshot CLI report from `verify-backup`
includes the same result under `ncd_check`. A failed or unsupported export
leaves the MGU scan result unchanged.

On success, click **Export NCD…** in the report to reuse that snapshot
directory and choose a new local file. The suggested name comes from the
CAFD revision. The exporter rechecks the folder on disk. A successful
self-check establishes internal consistency only. An independent reference
comparison and recovery on hardware are separate tests.

Alternatively, click **Export NCD…** under **Offline / BimmerCode** and
select the snapshot directory. The CLI equivalent is

```sh
python ssh_enable.py export-ncd --backup "BEFORE" --output "CAFD_00003E52_008_010_124.ncd"
```

The exporter accepts only verified schema 2 snapshots with CAFD
`00003E52_008.010.124` and the exact observed DID set and lengths.
It takes the S0 header from the captured F101 CAFD record and writes
`3000–3016` as 32-byte S2 chunks with a final S5 count. The seven-byte
`37FE` was absent from the reference NCD and remains in the snapshot.
Its meaning is unknown. The exporter checks the generated records against
the source, creates the file exclusively, then reads it back. Existing
files are never overwritten. Keep exported files private.

One real export matched its independent BimmerCode reference byte for byte,
including line endings, all 102 data records and the checksums. The exporter
does not read that reference. To check a second pair offline, run
**Inspect NCD…** on both files and compare their SHA-256 fingerprints.

[BimmerUtility NCD Compare](https://www.bimmerutility.com/ncd-compare)
can compare two files offline. Import of this export in that application
has not been tested. There is no validated write-back, signing or
post-flash compatibility check. A successful export is no basis to flash.

## Snapshot format and failure modes

The four files live in a unique folder under `data/preflight/` next to the
source launcher or packaged executable. The folder name includes the VIN.
Keep it private and encrypted at rest. The directory is ignored by Git.
The GUI saves console output for every session, including capture and offline
checks. Use **Open logs folder** to find the file. The CLI skips automatic
frame traces for capture. Explicit `--log` and `--verbose` may expose
diagnostic bytes. Never attach raw backups or traces to public issues.

* `backup.json` schema 2 records UTC capture start, VIN checks, parsed SVK,
  CAFD, identification DIDs, coding bytes as hex, rejection counts, second-pass
  SHA-256, `issues` and `verified`. New snapshots include a checksummed `vcm`
  object with gateway identity status and, on a VIN match, the gateway VIN
  and three hex or null fields. The second digest covers the sorted coding
  dictionary serialized by Python's `json.dumps(..., sort_keys=True)` in ASCII.
* `coding_MGU.txt` lists the first pass in DID order. `RESTORE.txt` describes
  the snapshot and its limits. Both are checked against the JSON.
* `SHA256SUMS` is written last and covers all three files. Verification checks
  the exact manifest against fixed filenames and the bytes on disk, then
  checks the contents independently. Preserve LF endings when copying.
  SHA-256 detects accidental damage. Anyone able to replace the entire folder
  can also replace the hashes. No signature or authenticity claim is made.

The existing [HSFZ transport](../mgu7/hsfz.py) sends UDS ReadDataByIdentifier
(`0x22`). Both passes cover the project's entire candidate range
`3000–3FFF`, with one identification scan of `F100–F1FF` between them.
Only the exact out-of-range response `7F 22 31` counts as a gap. It says
nothing about data available under different conditions. The old 16-gap
cutoff could miss later blocks. An ambiguous response, wrong echo, empty
payload, timeout or other rejection aborts acquisition. An unsupported
identification DID returning another negative response can thus stop a run.

The verifier checks both coding passes for agreement, nonempty coding,
coverage counts, VIN consistency, parsed SVK against raw F101, supported
BTLD, SWFL and a single usable CAFD. Missing or ambiguous CAFD, ID
`FFFFFFFF`, and version `255.255.255` fail verification. Missing source
HWEL is reported separately in planning. Older folders have no evidence of
a second full scan and cannot be promoted just by recomputing checksums.
Keep them as historical references.

## Feasibility and further validation

The review covered [open](https://github.com/cauliflowermossgrape/idrive7-8-ssh-root/issues?q=is%3Aissue%20is%3Aopen)
and [closed issues](https://github.com/cauliflowermossgrape/idrive7-8-ssh-root/issues?q=is%3Aissue%20is%3Aclosed).
These are field reports, not controlled protocol tests.

* [#71](https://github.com/cauliflowermossgrape/idrive7-8-ssh-root/issues/71)
  reports different CAFD revisions with unchanged HWEL and BTLD, and an
  invalidated CAFD on a later integration level. The successful recovery used
  other tooling. The author did not restore from Preflight. The maintainer
  describes Preflight as a reference. This checkout's GUI entry point
  previously exposed no such action.
* [#91](https://github.com/cauliflowermossgrape/idrive7-8-ssh-root/issues/91)
  distinguishes missing CAFD assignment from applying coding for an existing
  revision. [#10](https://github.com/cauliflowermossgrape/idrive7-8-ssh-root/issues/10),
  [#29](https://github.com/cauliflowermossgrape/idrive7-8-ssh-root/issues/29),
  [#73](https://github.com/cauliflowermossgrape/idrive7-8-ssh-root/issues/73)
  and [#98](https://github.com/cauliflowermossgrape/idrive7-8-ssh-root/issues/98)
  raise separate concerns about persistence, camera, audio and calibration.
  A matching DID dump cannot certify these functions or Digital Key pairings.

CAFD identifies versioned coding definitions and rules. NCD (net coding
data) represents concrete coding values associated with a definition.
A record in the SVK identifies a revision without supplying its definitions.
The mapping from raw DIDs to groups, offsets, masks, lengths and any required
integrity data has not been established for these MGUs. No conversion by
renaming or concatenating files is supported. VO coding derives vehicle
defaults from FA (vehicle order) and matching rules. It can differ from
personalized FDL settings. See the [coding data overview](https://services.bmwonlinetool.com/en/guides/bmw-coding-programming-activation/index)
and [OpenCAFDMap's comparison documentation](https://github.com/shamair28/OpenCAFDMap#readme).

[OpenCAFDMap](https://github.com/shamair28/OpenCAFDMap) provides useful
read-only comparison concepts, but its NCD workflow uses E-Sys and matching
data. [python-udsoncan](https://github.com/pylessard/python-udsoncan/blob/master/udsoncan/services/ReadDataByIdentifier.py)
offers generic UDS codecs. Neither establishes the MGU-specific mapping.
The implementation therefore reuses the repository's discovery, transport,
echo validation and SVK parser. Flash, enrollment, key management and SSH
modules supply no verified coding writer and are outside the plan.

### Development plan for recovery

1. Authorized bench captures paired with known-good reference coding,
   exact CAFD, FA, actual ECU inventory, hardware, software and I-Step for
   each supported variant. Demonstrate coverage and lossless offline
   round trips, including sparse data and user changes.
2. Validate CAFD compatibility and VO rules from lawfully available data.
   Establish any required manufacturer authorization and signed coding
   material for that specific ECU. No signer or bypass is provided.
3. Obtain explicit approval before implementing writes. Validate any future
   transfer, interruption recovery and rollback procedure on isolated
   hardware. Require independent read-back, persistence across restarts,
   fault checks and functional tests before claiming restoration.

## Maps on cluster dependency report

Use two existing local checkouts of [mgu-store](https://github.com/robertnisipeanu/mgu-store)
and [idrive-apps](https://github.com/robertnisipeanu/idrive-apps).
The HMI choice is explicit. No connection or automatic variant guess is made.

```sh
python -m mgu7.maps_plan "../mgu-store" "../idrive-apps" --hmi ID7
python -m mgu7.maps_plan "../mgu-store" "../idrive-apps" --hmi ID8
```

The report follows `requires` from the Store and Maps apps, checks numeric
minimum versions, HMI restrictions and cycles, and rejects unreviewed IDs.
It reads only JSON metadata. On [Store 9d128a4](https://github.com/robertnisipeanu/mgu-store/tree/9d128a437123f7edc70dc6be021e761f84320089)
and [apps 8afcf21](https://github.com/robertnisipeanu/idrive-apps/tree/8afcf2122ebf3f38fdda6ef2edf478f88d05b6d8)
the Store requires `mgu-deploy`, `mgu-python`, `mgu-updater`, `mgu-render`,
`mgu-store-fonts` and `mgu-store-guard` directly or indirectly. Maps adds
`cluster-render`, `waze-on-cluster` and `robertn_waze_cluster`. No unrelated
app is selected. Absent tool HMI restrictions do not prove compatibility.

A source dependency report cannot verify released packages, Store bootstrap
behavior or installed state. The upstream Maps installation can patch
phone projection services. No installation hook is evaluated here.
Both upstream projects declare GPL-3.0-or-later with file-specific exceptions.
See their [Store license](https://github.com/robertnisipeanu/mgu-store/blob/main/LICENSE)
and [apps notices](https://github.com/robertnisipeanu/idrive-apps#license).
No third-party source, binaries or BMW datasets are bundled by this change.

## Tests

Run `python -m unittest discover -s tests` with Tk and a display
(`xvfb-run -a python -m unittest discover -s tests` on headless Linux).
The suite uses synthetic data and a loopback gateway. The CI matrix covers
Windows, Linux, Apple Silicon and Intel macOS. A configured job is not a
successful run or hardware validation.
