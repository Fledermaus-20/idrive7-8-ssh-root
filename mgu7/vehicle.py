"""Offline vehicle evidence. XML references never replace measured data."""
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET


def _levels(body):
    if len(body) not in (8, 16, 24):
        return {}
    levels = {}
    for key, (series, year, month, patch) in zip(
            ('current', 'previous', 'factory'), struct.iter_unpack('>4sBBH', body)):
        if (not re.fullmatch(b'[A-Z0-9]{4}', series) or year > 99
                or not 1 <= month <= 12 or patch > 999):
            return {}
        levels[key] = '%s-%02d-%02d-%03d' % (series.decode('ascii'), year, month, patch)
    return levels


def validate_vcm(data):
    if 'vcm' not in data:
        return
    vcm = data['vcm']
    if not isinstance(vcm, dict):
        raise ValueError('Invalid VCM record')
    for key in ('100B', '3F06', '3F07'):
        value = vcm.get(key)
        if value is not None and (not isinstance(value, str) or not re.fullmatch('(?:[0-9a-f]{2})+', value)):
            raise ValueError('Invalid VCM payload ' + key)
    status = vcm.get('gateway')
    if status == 'VIN matched':
        if set(vcm) != {'gateway', 'vin', '100B', '3F06', '3F07'} or vcm['vin'] != data['vin']:
            raise ValueError('Incomplete VCM record')
    elif status not in ('VIN mismatch', 'VIN unavailable') or len(vcm) != 1:
        raise ValueError('Invalid gateway evidence')


def report(data):
    """Summarize a checked snapshot, including earlier schema 2 captures."""
    vcm = data.get('vcm', {})
    raw = {key: bytes.fromhex(vcm[key]) for key in ('100B', '3F06', '3F07') if vcm.get(key)}
    addresses = raw.get('3F07', b'')
    count = int.from_bytes(addresses[:2], 'big')
    # Only a tentative configured list. Never use these bytes as diagnostic targets.
    configured = (['%02X' % n for n in addresses[2:]]
                  if count and count == len(addresses) - 2 == len(set(addresses[2:])) else [])
    return {
        'taken': data['taken'], 'verified': data['verified'], 'issues': data['issues'],
        'coding_blocks': len(data['coding']), 'coding_bytes': sum(len(v) // 2 for v in data['coding'].values()),
        'cafd': data['cafd'], 'mgu_svk': data['svk'], 'gateway': vcm.get('gateway', 'not captured'),
        'vcm_bytes': {key: len(value) for key, value in raw.items()},
        'experimental_istep': _levels(raw.get('100B', b'')),
        'experimental_configured_addresses': configured,
        'fa_options_verified': False, 'full_svt_verified': False, 'can_restore': False,
    }


def _one(parent, path):
    nodes = parent.findall(path)
    if len(nodes) != 1:
        raise ValueError('Missing or ambiguous XML element: ' + path)
    return nodes[0]


def _field(value, pattern=r'[A-Za-z0-9_-]{1,48}'):
    if not value or not re.fullmatch(pattern, value.strip()):
        raise ValueError('Missing or invalid vehicle XML field')
    return value.strip()


def _fa(order):
    result = {key: _field(order.get(key)) for key in
              ('series', 'typeKey', 'timeCriteria', 'colourCode', 'fabricCode', 'faVersion')}
    for code in ('saCode', 'eCode', 'hoCode'):
        groups = order.findall(code + 's')
        if not groups and code != 'saCode':
            continue
        group = _one(order, code + 's')
        entries = [_field(node.text) for node in group.findall(code)]
        if len(entries) != len(group) or len(entries) != len(set(entries)):
            raise ValueError('Unexpected or duplicate equipment code')
        result[code + 's'] = entries
    return result


def _svt(inventory):
    ecus = {}
    for ecu in inventory.findall('ecu'):
        address = _one(ecu, 'diagnosticAddresses/diagnosticAddress')
        offset = int(_field(address.get('physicalOffset'), '[0-9]{1,3}'))
        if offset > 255 or '%02X' % offset in ecus:
            raise ValueError('Invalid or duplicate ECU address')
        parts = []
        for part in ecu.findall('standardSVK/partIdentification'):
            kind = _field(_one(part, 'processClass').text)
            ident = _field(_one(part, 'id').text, '[A-Fa-f0-9]{8}')
            version = [int(_field(_one(part, name).text, '[0-9]{1,3}'))
                       for name in ('mainVersion', 'subVersion', 'patchVersion')]
            if max(version) > 255:
                raise ValueError('Invalid component version')
            parts.append('%s %s_%03d.%03d.%03d' % (kind, ident.upper(), *version))
        ecus['%02X' % offset] = {'name': _field(ecu.get('baseVariant')), 'parts': parts}
    if not ecus:
        raise ValueError('No ECUs in SVT')
    return ecus


def read_xml(path, kind, vin):
    """Read one bounded, UTF-8 FA or SVT export as an unverified reference."""
    limit = 4 * 1024 * 1024
    path = Path(path)
    if not path.is_file():
        raise ValueError('Expected a local vehicle XML file')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit or b'\x00' in raw or b'<!DOCTYPE' in raw:
        raise ValueError('Unsupported vehicle XML size, encoding or DTD')
    try:
        root = ET.fromstring(raw.decode('utf-8-sig'))
    except ET.ParseError as exc:
        raise ValueError('Malformed vehicle XML') from exc
    namespace = '{http://bmw.com/2005/psdz.data.%s}' % kind
    if kind == 'fa' and root.tag == 'faList':
        root = _one(root, 'id/' + namespace + 'fa')
    if kind not in ('fa', 'svt') or root.tag != namespace + kind:
        raise ValueError('Expected BMW ' + kind.upper() + ' XML')
    for node in root.iter():
        node.tag = node.tag.removeprefix(namespace)
    header = _one(root, 'header')
    claimed = header.get('vinLong', '').strip().upper()
    if claimed and claimed != vin:
        raise ValueError('XML VIN mismatch')
    details = _fa(_one(root, 'standardFA')) if kind == 'fa' else _svt(_one(root, 'standardSVT'))
    return {'vin_matched': bool(claimed), 'reference_only': True, kind: details}
