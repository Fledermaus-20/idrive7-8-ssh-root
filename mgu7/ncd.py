"""Offline inspection of the observed BimmerCode S0/S2/S5 export layout."""
import binascii
import hashlib
from pathlib import Path

from . import diag, preflight


def _record(line, kind, number):
    if not line.startswith(kind):
        raise ValueError('Expected %s on line %d' % (kind.decode(), number))
    try:
        raw = binascii.unhexlify(line[2:])
    except binascii.Error as exc:
        raise ValueError('Invalid hex on line %d' % number) from exc
    if not raw or len(raw) != raw[0] + 1 or sum(raw) % 256 != 255:
        raise ValueError('Invalid S-record length or checksum on line %d' % number)
    return raw[1:-1]


def inspect_ncd(path, backup=None):
    """Report structure and optional candidate DID matches, never coding values."""
    # The supported range has at most 1 MiB of payload and S5 counts at most 65535 records.
    with Path(path).open('rb') as stream:
        content = stream.read(4 * 1024 * 1024 + 1)
    if len(content) > 4 * 1024 * 1024:
        raise ValueError('NCD exceeds supported size')
    lines = content.rstrip(b'\r\n').splitlines()
    if len(lines) < 3:
        raise ValueError('Incomplete NCD')
    header = _record(lines[0], b'S0', 1)
    if len(header) != 9 or header[:2] != b'\0\0':
        raise ValueError('Unsupported NCD header')
    cafd = diag.SvkRecord(5, int.from_bytes(header[2:6], 'big'), *header[6:])
    if cafd.version in (0, 0xFFFFFFFF) or cafd.trip == (255, 255, 255):
        raise ValueError('Invalid CAFD in NCD header')
    count = _record(lines[-1], b'S5', len(lines))
    if len(count) != 2 or int.from_bytes(count, 'big') != len(lines) - 2:
        raise ValueError('S5 count does not match S2 records')

    groups = {}
    for number, line in enumerate(lines[1:-1], 2):
        record = _record(line, b'S2', number)
        if len(record) < 4:
            raise ValueError('Empty S2 data on line %d' % number)
        prefix = int.from_bytes(record[:2], 'big')
        if not preflight.CODING_RANGE[0] <= prefix <= preflight.CODING_RANGE[1]:
            raise ValueError('Unsupported S2 address on line %d' % number)
        group = groups.setdefault('%04X' % prefix, bytearray())
        if record[2] != len(group) or len(group) + len(record) - 3 > 256:
            raise ValueError('Gap, overlap or unsupported offset on line %d' % number)
        group.extend(record[3:])

    report = {'sha256': hashlib.sha256(content).hexdigest(), 'cafd': str(cafd),
              's2_records': len(lines) - 2, 'payload_bytes': sum(map(len, groups.values())),
              'address_groups': len(groups), 'can_restore': False}
    if backup is not None:
        source = preflight.verify_backup(backup)
        if source['cafd'] != str(cafd):
            raise ValueError('CAFD mismatch between NCD and snapshot')
        coding = source['coding']
        common = groups.keys() & coding.keys()
        changed = sorted(k for k in common if groups[k].hex() != coding[k])
        report.update(mapping='Experimental: S2 address prefix as DID. Vehicle identity unverified.',
                      identical=len(common) - len(changed), changed=changed,
                      only_ncd=sorted(groups.keys() - coding.keys()),
                      only_snapshot=sorted(coding.keys() - groups.keys()))
    return report
