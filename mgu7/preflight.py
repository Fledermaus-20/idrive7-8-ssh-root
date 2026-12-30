"""Read-only MGU DID snapshots and offline comparisons. No NCD encoder or writer."""
import datetime
import hashlib
import json
from pathlib import Path
import re
import tempfile

from . import diag, vehicle
from .hsfz import HsfzError, MGU, Profile, P_FA, P_ISTEP, TESTER, TYPE_DIAG, X

ZGW = 0x10

P_CODING = Profile('coding-scan', 2001, 80, 50, 0)
CODING_RANGE = (0x3000, 0x3FFF)
IDENT_RANGE = (0xF100, 0xF1FF)
FILES = ('backup.json', 'coding_MGU.txt', 'RESTORE.txt')

RESTORE_NOTE = """MGU read-only reference, schema 2
VIN: {vin}
Taken: {taken} UTC
CAFD: {cafd}
Coding blocks: {blocks}
Snapshot verified: {verified}

Keep this folder private. Check it with ssh_enable.py verify-backup --backup DIR.
Use restore-plan --backup DIR --target OTHER_DIR for an offline comparison.
Even identical reads cannot prove complete coding coverage or restorability.
This is not an NCD, a vehicle order (FA) or a recovery procedure. Do not flash
on the strength of this capture. No write-back or VO coding is implemented.
"""


def _read_did(client, dst, ident, profile=P_CODING):
    """Only an exact requestOutOfRange is a gap. Abort on ambiguous replies."""
    request = bytes((0x22, ident >> 8, ident & 0xFF))
    replies = [f.payload for f in client.request(dst, request, profile)
               if f.type == TYPE_DIAG and f.src == dst and f.dst == TESTER
               and f.payload != b'\x7f\x22\x78']
    if len(replies) != 1:
        raise HsfzError('Missing or ambiguous response for DID %04X' % ident)
    x = X(replies[0])
    if x.data == b'\x7f\x22\x31':
        return None
    x.require(request)
    if len(x.data) == 3:
        raise HsfzError('Empty response for DID %04X' % ident)
    return x.data[3:]


def _scan(client, bounds, label, log):
    first, last = bounds
    log('  %s (0x%04X-0x%04X)...' % (label, first, last))
    found, rejected = {}, 0
    for d in range(first, last + 1):
        if d > first and (d - first) % 512 == 0:
            log('    %s: %d / %d DIDs checked' % (label, d - first, last - first + 1))
        body = _read_did(client, MGU, d)
        if body is None:
            rejected += 1
        else:
            found['%04X' % d] = body.hex()
    log('    %d block(s), %d out of range' % (len(found), rejected))
    return found, rejected


def read_vin(client, dst=MGU):
    body = _read_did(client, dst, 0xF190)
    return body.decode('ascii', 'replace').strip('\x00 ') if body else None


def _read_vcm(client, vin, log):
    """Optional evidence after the MGU passes. Never mix two vehicle identities."""
    try:
        gateway_vin = read_vin(client, ZGW)
    except (HsfzError, OSError):
        gateway_vin = None
    if not _valid_vin(gateway_vin):
        return {'gateway': 'VIN unavailable'}
    if gateway_vin != vin:
        return {'gateway': 'VIN mismatch'}
    result = {'gateway': 'VIN matched', 'vin': gateway_vin}
    for did, profile in ((0x100B, P_ISTEP), (0x3F06, P_FA), (0x3F07, P_FA)):
        try:
            body = _read_did(client, ZGW, did, profile)
        except (HsfzError, OSError):
            body = None
        result['%04X' % did] = body.hex() if body else None
        log('  VCM %04X: %s' % (did, '%d bytes' % len(body) if body else 'unavailable'))
    return result


def _digest(blocks):
    return hashlib.sha256(json.dumps(blocks, sort_keys=True).encode('ascii')).hexdigest()


def _valid_vin(vin):
    return isinstance(vin, str) and vin != '0' * 17 and re.fullmatch('[A-HJ-NPR-Z0-9]{17}', vin)


def _issues(data):
    issues = []
    coding, ids = data['coding'], data['identification']
    for name, blocks, (first, last) in (
            ('coding', coding, CODING_RANGE), ('identification', ids, IDENT_RANGE)):
        if not isinstance(blocks, dict):
            raise ValueError('Invalid ' + name)
        for did, body in blocks.items():
            if (not re.fullmatch('[0-9A-F]{4}', did) or not first <= int(did, 16) <= last
                    or not isinstance(body, str) or not re.fullmatch('(?:[0-9a-f]{2})+', body)):
                raise ValueError('Invalid DID or payload in ' + name)
        gaps = data['out_of_range'][name]
        if type(gaps) is not int or gaps != last - first + 1 - len(blocks):
            issues.append('Incomplete ' + name + ' scan')
    if not coding:
        issues.append('No coding blocks')
    if (type(data['out_of_range']['second']) is not int
            or data['second_sha256'] != _digest(coding)
            or data['out_of_range']['second'] != data['out_of_range']['coding']):
        issues.append('Coding scans disagree')
    vin = data['vin']
    if (not _valid_vin(vin) or ids.get('F190') != vin.encode('ascii').hex()
            or data['vin_after'] != vin):
        issues.append('Missing, invalid or inconsistent VIN')
    if (not isinstance(data['cafd'], str) or not isinstance(data['svk'], list)
            or not all(isinstance(part, str) for part in data['svk'])):
        raise ValueError('Invalid MGU component list')
    if data.get('vcm', {}).get('gateway') == 'VIN mismatch':
        issues.append('Gateway VIN mismatch')
    try:
        actual = diag.parse_svk(bytes.fromhex('62 F1 01' + ids.get('F101', '')))
    except diag.DiagError:
        return issues + ['Missing or undecodable SVK']
    if data['svk'] != [str(r) for r in actual.records] or not actual.is_supported_mgu():
        issues.append('Changed or unsupported SVK')
    if not actual.all_named('SWFL'):
        issues.append('Missing SWFL')
    cafd = actual.find('CAFD')
    if (not cafd or cafd.version in (0, 0xFFFFFFFF) or cafd.trip == (255, 255, 255)
            or str(cafd) != data['cafd']):
        issues.append('Missing, ambiguous, invalid or inconsistent CAFD')
    return issues


def _coding_text(data):
    header = '# MGU (0x63) {cafd}  VIN {vin}  {taken} UTC\n'.format(**data)
    return header + ''.join('%s: %s\n' % item for item in sorted(data['coding'].items()))


def _checksums(files):
    return ''.join('%s  %s\n' % (hashlib.sha256(files[name]).hexdigest(), name)
                   for name in FILES)


def backup(client, svk, out_root, vin=None, log=print):
    """Capture both full coding passes, even across sparse DID ranges."""
    now = datetime.datetime.now(datetime.timezone.utc)
    reported = read_vin(client)
    if vin and vin.strip().upper() != reported:
        raise ValueError('MGU VIN differs from expected VIN')
    vin = reported or ''
    if not _valid_vin(vin):
        raise ValueError('A valid VIN is required for a snapshot')
    log('Reading MGU reference data (read-only). Both coding passes may take many minutes.')
    coding, gaps = _scan(client, CODING_RANGE, 'coding', log)
    ids, id_gaps = _scan(client, IDENT_RANGE, 'identification', log)
    second, second_gaps = _scan(client, CODING_RANGE, 'coding verification', log)
    data = {
        'schema': 2, 'taken': now.strftime('%Y-%m-%d %H:%M:%S'), 'vin': vin,
        'vin_after': read_vin(client), 'svk': [str(r) for r in svk.records],
        'cafd': str(svk.find('CAFD') or 'none'), 'coding': coding, 'identification': ids,
        'out_of_range': {'coding': gaps, 'identification': id_gaps, 'second': second_gaps},
        'second_sha256': _digest(second),
    }
    log('Reading gateway VIN and optional VCM data (read-only)...')
    data['vcm'] = _read_vcm(client, vin, log)
    log('  Gateway: ' + data['vcm']['gateway'])
    data['issues'] = _issues(data)
    data['verified'] = not data['issues']
    files = {
        'backup.json': json.dumps(data, indent=1).encode('utf-8'),
        'coding_MGU.txt': _coding_text(data).encode('ascii'),
        'RESTORE.txt': RESTORE_NOTE.format(blocks=len(coding), **data).encode('ascii'),
    }
    Path(out_root).mkdir(parents=True, exist_ok=True)
    prefix = now.strftime('%Y%m%d-%H%M%S-') + vin + '-'
    folder = Path(tempfile.mkdtemp(prefix=prefix, dir=str(out_root)))
    for name, content in files.items():
        (folder / name).write_bytes(content)
    # Write the manifest last. Interrupted folders fail verification.
    (folder / 'SHA256SUMS').write_bytes(_checksums(files).encode('ascii'))
    if load_snapshot(folder) != data:
        raise ValueError('Snapshot read-back failed')
    data['folder'] = str(folder)
    return data


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate JSON key')
    return result


def load_snapshot(folder):
    """Read structurally valid evidence, even when scan verification failed."""
    folder = Path(folder)
    files = {}
    for name in (*FILES, 'SHA256SUMS'):
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('Missing or unsafe file: ' + name)
        files[name] = path.read_bytes()
    if files['SHA256SUMS'] != _checksums(files).encode('ascii'):
        raise ValueError('SHA256SUMS mismatch or incomplete manifest')
    data = json.loads(files['backup.json'].decode('utf-8'), object_pairs_hook=_unique_keys)
    if not isinstance(data, dict) or type(data.get('schema')) is not int or data['schema'] != 2:
        raise ValueError('Unsupported or legacy snapshot: no full scan evidence')
    try:
        datetime.datetime.strptime(data['taken'], '%Y-%m-%d %H:%M:%S')
        vehicle.validate_vcm(data)
        issues = _issues(data)
        verified = not issues
        if data['verified'] is not verified or data['issues'] != issues:
            raise ValueError('Inconsistent verification result')
        if files['coding_MGU.txt'] != _coding_text(data).encode('ascii'):
            raise ValueError('Coding text disagrees with JSON')
        note = RESTORE_NOTE.format(blocks=len(data['coding']), **data)
        if files['RESTORE.txt'] != note.encode('ascii'):
            raise ValueError('Inconsistent restore note')
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError('Invalid snapshot structure') from exc
    return data


def verify_backup(folder):
    """Recheck the files and the scan evidence without trusting the stored flag."""
    data = load_snapshot(folder)
    if not data['verified']:
        raise ValueError('; '.join(data['issues']))
    return data


def restore_plan(folder, target=None):
    """Compare local evidence only. No transport, commands or write payloads."""
    source = verify_backup(folder)
    blockers = ['Complete NCD, FA and SVT not established', 'CAFD compatibility unproven',
                'I-Step compatibility unknown',
                'Write-back not validated']
    plan = {'dry_run': True, 'can_restore': False, 'blockers': blockers,
            'source_svk': source['svk'], 'source_blocks': len(source['coding']),
            'source_cafd': source['cafd'], 'same_cafd_revision': None,
            'source_report': vehicle.report(source), 'cafd_status': 'no target'}
    if not any(r.startswith('HWEL ') for r in source['svk']):
        blockers.append('Missing source HWEL')
    if target is None:
        blockers.append('No target snapshot supplied')
        return plan
    current = load_snapshot(target)
    blockers.extend('Target: ' + issue for issue in current['issues'])
    plan['target_verified'] = current['verified']
    plan['target_cafd'] = current['cafd']
    plan['target_report'] = vehicle.report(current)
    if current['vin'] != source['vin']:
        blockers.append('VIN mismatch')
        plan['cafd_status'] = 'different vehicle'
    elif current['verified']:
        plan['same_cafd_revision'] = current['cafd'] == source['cafd']
        if plan['same_cafd_revision']:
            plan['cafd_status'] = 'same revision'
        elif current['cafd'].split('_')[0] == source['cafd'].split('_')[0]:
            plan['cafd_status'] = 'revision changed'
        else:
            plan['cafd_status'] = 'identifier changed'
    else:
        plan['cafd_status'] = 'unverified target'
    if current['cafd'] != source['cafd']:
        blockers.append('CAFD mismatch')
    if current['identification'].get('F101') != source['identification']['F101']:
        blockers.append('SVK mismatch')
    for kind in ('HWEL', 'BTLD', 'SWFL'):
        before_parts, after_parts = (sorted(r for r in item['svk'] if r.startswith(kind + ' '))
                                     for item in (source, current))
        if before_parts != after_parts:
            blockers.append(kind + ' mismatch')
    old = plan['source_report']['experimental_istep'].get('current')
    new = plan['target_report']['experimental_istep'].get('current')
    if old and new and old != new:
        blockers.append('I-Step mismatch (experimental)')
    for key, name in (('3F06', 'FA'), ('3F07', 'configured ECU list')):
        a, b = source.get('vcm', {}).get(key), current.get('vcm', {}).get(key)
        if a and b and a != b:
            blockers.append('Raw %s differs' % name)
    plan['target_svk'] = current['svk']
    before, after = source['coding'], current['coding']
    plan['missing'] = sorted(before.keys() - after.keys())
    plan['additional'] = sorted(after.keys() - before.keys())
    plan['changed'] = sorted(d for d in before.keys() & after.keys() if before[d] != after[d])
    return plan
