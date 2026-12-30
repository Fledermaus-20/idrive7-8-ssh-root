"""Offline inspection and experimental export of the observed S0/S2/S5 layout."""
import binascii
import hashlib
import os
from pathlib import Path

from . import diag, preflight

# Observed lengths for 3000 through 3016, in order. Other revisions need paired captures.
_LENGTHS_124 = (151, 150, 150, 150, 150, 151, 150, 150, 150, 150, 150, 80,
                150, 150, 100, 10, 30, 249, 252, 150, 5, 8, 132)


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
    return _inspect(content, preflight.verify_backup(backup) if backup is not None else None)


def _inspect(content, source):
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
    if source is not None:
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


def _encode_record(kind, body):
    raw = bytes([len(body) + 1]) + body
    return kind + raw.hex().upper().encode('ascii') + b'%02X\r\n' % (255 - sum(raw) % 256)


def _build_ncd(source):
    if not source['verified']:
        raise ValueError('Snapshot verification failed')
    if source['cafd'] != 'CAFD 00003E52_008.010.124':
        raise ValueError('Export is only supported for CAFD 00003E52_008.010.124')
    coding = source['coding']
    sizes = {'%04X' % (0x3000 + i): size for i, size in enumerate(_LENGTHS_124)}
    # 37FE was present only in the snapshot. Its purpose remains unknown.
    if {k: len(v) // 2 for k, v in coding.items()} != {**sizes, '37FE': 7}:
        raise ValueError('Unexpected DID set or block lengths for this CAFD')

    svk = diag.parse_svk(bytes.fromhex('62 F1 01' + source['identification']['F101']))
    cafd = svk.find('CAFD')
    header = cafd.version.to_bytes(4, 'big') + bytes(cafd.trip)
    records = [_encode_record(b'S0', b'\0\0' + header)]
    for did in sizes:
        block = bytes.fromhex(coding[did])
        for offset in range(0, len(block), 32):
            address = bytes.fromhex(did) + bytes([offset])
            records.append(_encode_record(b'S2', address + block[offset:offset + 32]))
    records.append(_encode_record(b'S5', (len(records) - 1).to_bytes(2, 'big')))
    content = b''.join(records) + b'\n'
    report = _inspect(content, source)
    if report['identical'] != len(sizes) or report['only_snapshot'] != ['37FE'] or report['only_ncd']:
        raise ValueError('NCD round-trip verification failed')
    return content, report


def check_export(source):
    """Test a checked snapshot in memory without a reference file or vehicle."""
    try:
        _, report = _build_ncd(source)
    except ValueError as exc:
        return {'passed': False, 'reason': str(exc)}
    return {'passed': True, 'blocks': report['identical'], 'payload_bytes': report['payload_bytes'],
            'only_snapshot': report['only_snapshot'], 'sha256': report['sha256']}


def export_ncd(backup, output):
    """Create a new local file from a verified snapshot without reading a reference NCD."""
    path = Path(output)
    if path.suffix.lower() != '.ncd':
        raise ValueError('Choose a new .ncd file')
    content, report = _build_ncd(preflight.verify_backup(backup))

    stream = open(path, 'xb+', opener=lambda name, flags: os.open(name, flags, 0o600))
    try:
        with stream:
            stream.write(content)
            stream.seek(0)
            if stream.read() != content:
                raise OSError('Export read-back failed')
    except (OSError, KeyboardInterrupt):
        path.unlink(missing_ok=True)
        raise
    return report
