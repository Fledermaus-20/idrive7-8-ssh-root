"""Read-only coding backup checks, against a fake ENET gateway. No real vehicle, no writes."""
import io
import json
import os
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mgu7 import diag, hsfz, ncd, preflight, vehicle
import ssh_enable

TESTER = 0xF4
MGU = 0x63
VIN = 'WBA00000000000000'

# Include the very last DID after a long run of explicit negative responses.
CODING = {0x3000: b'\x11\x22\x33', 0x3001: b'\xaa\xbb', 0x3002: b'\x01',
          0x3003: b'\xde\xad\xbe\xef', 0x3004: b'\x00', 0x3005: b'\x7f\x7f', 0x3FFF: b'\x23'}
IDENT = {0xF100: b'\x01\x02', 0xF102: b'\x03'}


def _svk_record(cls, ident, a, b, c):
    return bytes([cls]) + struct.pack('>I', ident) + bytes([a, b, c])


# 62 F1 01 + records (BTLD 00003F36 makes it a supported MGU; one CAFD, one SWFL)
SVK = bytes.fromhex('62F101') + (
    _svk_record(0x01, 0x0000786A, 1, 3, 2) +      # HWEL
    _svk_record(0x06, 0x00003F36, 30, 16, 6) +     # BTLD
    _svk_record(0x08, 0x00005CC5, 30, 16, 2) +     # SWFL
    _svk_record(0x05, 0x00003E52, 8, 10, 128))     # CAFD


class SimulatedMGU:
    def __init__(self, svk=SVK, coding=CODING, vin=VIN, vcm=None):
        self.vcm = vcm if vcm is not None else {0xF190: vin.encode('ascii')}
        self.svk = svk
        self.vin = vin
        self.coding = coding

    def request(self, dst, payload, profile):
        assert len(payload) == 3 and payload[0] == 0x22
        did = int.from_bytes(payload[1:], 'big')
        if dst == 0x10:
            assert did in (0xF190, 0x100B, 0x3F06, 0x3F07)
            body = self.vcm.get(did)
            reply = b'\x62' + payload[1:] + body if body else b'\x7f\x22\x31'
            return [hsfz.T(hsfz.TYPE_DIAG, dst, TESTER, reply)]
        assert dst == MGU
        if did == 0xF101:
            reply = self.svk
        elif did == 0xF190:
            reply = b'\x62\xf1\x90' + self.vin.encode('ascii')
        elif did in IDENT:
            reply = b'\x62' + payload[1:] + IDENT[did]
        elif did in self.coding:
            reply = b'\x62' + payload[1:] + self.coding[did]
        else:
            reply = b'\x7f\x22\x31'
        return [hsfz.T(hsfz.TYPE_DIAG, MGU, TESTER, reply)]


class FakeGateway:
    """Answers 0x22 reads over HSFZ and records every UDS service id it was sent."""

    def __init__(self):
        self.unit = SimulatedMGU()
        self.sids = []
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(('127.0.0.1', 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        conn, _ = self.srv.accept()
        buf = b''
        try:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 6:
                    length, ftype = struct.unpack('>IH', buf[:6])
                    if len(buf) < 6 + length:
                        break
                    src, dst, payload = buf[6], buf[7], buf[8:6 + length]
                    buf = buf[6 + length:]
                    if payload:
                        self.sids.append(payload[0])
                    resp = self.unit.request(dst, payload, None)[0].payload
                    body = bytes((dst, TESTER)) + resp
                    conn.sendall(struct.pack('>IH', len(body), hsfz.TYPE_DIAG) + body)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.srv.close()


class PreflightTests(unittest.TestCase):
    def setUp(self):
        # Skip only the inter-request quiet window on the loopback gateway.
        quiet = patch.object(preflight.P_CODING, 'quiet_ms', 0)
        quiet.start()
        self.addCleanup(quiet.stop)
        self.gw = FakeGateway()
        self.client = hsfz.EnetClient('127.0.0.1', self.gw.port)
        self.client.connect()

    def tearDown(self):
        self.client.close()
        self.gw.close()

    def test_backup_is_complete_verified_and_read_only(self):
        svk = diag.read_svk(self.client)
        self.assertIsNotNone(svk.find('BTLD', '00003F36'))
        with tempfile.TemporaryDirectory() as tmp:
            result = preflight.backup(self.client, svk, tmp, log=lambda *a: None)

            # every present coding block captured, and the whole thing verified
            self.assertEqual(set(result['coding']), {'%04X' % d for d in CODING})
            self.assertTrue(result['verified'])
            self.assertEqual(result['vin'], VIN)

            folder = result['folder']
            for name in ('backup.json', 'coding_MGU.txt', 'RESTORE.txt', 'SHA256SUMS'):
                self.assertTrue(os.path.isfile(os.path.join(folder, name)), name)

            note = Path(folder, 'RESTORE.txt').read_text()
            self.assertIn('vehicle order', note)
            self.assertIn('read-only', note)

            coding_txt = Path(folder, 'coding_MGU.txt').read_text()
            self.assertIn('3000: 112233', coding_txt)

        # read-only: the tool sent nothing but 0x22 ReadDataByIdentifier
        self.assertEqual(set(self.gw.sids), {0x22})
        for forbidden in (0x2E, 0x31, 0x27, 0x10, 0x11, 0x34, 0x14):
            self.assertNotIn(forbidden, self.gw.sids)

    def test_verify_flags_a_changing_block(self):
        # a gateway whose coding read differs the second time must not verify
        svk = diag.read_svk(self.client)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(preflight, '_read_did', changing_reader(0x3000, CODING[0x3000])):
                result = preflight.backup(self.client, svk, tmp, log=lambda *a: None)
            self.assertFalse(result['verified'])
            with self.assertRaisesRegex(ValueError, 'disagree'):
                preflight.verify_backup(result['folder'])

    def test_cli_preflight_uses_only_reads_and_no_default_trace(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ssh_enable, 'HERE', tmp), \
                patch.object(hsfz, 'EnetClient', return_value=self.client), \
                patch.object(self.client, 'connect'), patch('sys.stdout', io.StringIO()):
            reports = []
            self.assertEqual(ssh_enable.main(['preflight', '--gateway', '127.0.0.1'],
                                             on_report=lambda report, vin: reports.append(report)), 0)
            self.assertEqual(reports[0]['gateway'], 'VIN matched')
            self.assertEqual(reports[0]['vcm_bytes'], {})
            folder, = Path(tmp, 'data/preflight').iterdir()
            self.assertTrue(preflight.verify_backup(folder)['verified'])
            self.assertFalse(Path(tmp, 'data/logs').exists())
        self.assertEqual(set(self.gw.sids), {0x22})


def changing_reader(did, first):
    original = preflight._read_did
    values = iter([first, b'changed'])

    def read(client, dst, ident, *args):
        return next(values) if ident == did else original(client, dst, ident, *args)
    return read


def _srec(kind, body):
    raw = bytes([len(body) + 1]) + body
    return kind + raw.hex() + '%02x' % (~sum(raw) & 255)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name, 'Daten ä')
        self.original = self.capture()
        self.folder = Path(self.original['folder'])

    def capture(self, **kw):
        client = SimulatedMGU(**kw)
        return preflight.backup(client, diag.read_svk(client), self.root, log=lambda *_: None)

    def test_gateway_reads_and_firmware_comparison(self):
        record = struct.pack('>4sBBH', b'F020', 21, 11, 530)
        vcm = {0xF190: VIN.encode(), 0x100B: record * 3, 0x3F06: b'raw', 0x3F07: b'\0\2\x10\x63'}
        source = self.capture(vcm=vcm)
        report = vehicle.report(preflight.verify_backup(source['folder']))
        self.assertEqual(report['experimental_istep']['current'], 'F020-21-11-530')
        self.assertEqual(report['experimental_configured_addresses'], ['10', '63'])
        self.assertEqual(report['vcm_bytes']['3F06'], 3)
        self.assertFalse(report['full_svt_verified'] or report['fa_options_verified'])
        vcm.update({0x100B: record[:-1] + b'\x13', 0x3F06: b'other', 0x3F07: b'\0\1\x63'})
        target = self.capture(vcm=vcm, svk=SVK[:26] + b'\x04' + SVK[27:])
        plan = preflight.restore_plan(source['folder'], target['folder'])
        self.assertEqual(plan['cafd_status'], 'same revision')
        self.assertFalse(plan['can_restore'])
        for reason in ('I-Step mismatch (experimental)', 'Raw FA differs',
                       'Raw configured ECU list differs', 'SWFL mismatch'):
            self.assertIn(reason, plan['blockers'])

    def test_incomplete_or_unavailable_gateway_does_not_invent_data(self):
        for vcm in ({}, {0xF190: VIN.encode(), 0x100B: b'F020\x15\x0d\x02\x12',
                         0x3F07: b'\0\2\x63'}):
            snapshot = self.capture(vcm=vcm)
            report = vehicle.report(snapshot)
            self.assertTrue(report['verified'])
            self.assertEqual(report['experimental_istep'], {})
            self.assertEqual(report['experimental_configured_addresses'], [])
        mismatch = self.capture(vcm={0xF190: (VIN[:-1] + '1').encode(), 0x3F06: b'other'})
        self.assertEqual(mismatch['vcm'], {'gateway': 'VIN mismatch'})
        with self.assertRaisesRegex(ValueError, 'Gateway VIN mismatch'):
            preflight.verify_backup(mismatch['folder'])
        with patch.object(preflight, '_read_did', side_effect=[
                VIN.encode(), hsfz.HsfzError('timeout'), b'raw', None]):
            partial = preflight._read_vcm(None, VIN, lambda *_: None)
        self.assertIsNone(partial['100B'])
        self.assertEqual(partial['3F06'], b'raw'.hex())

    def test_old_schema_two_and_malformed_vcm(self):
        path = self.folder / 'backup.json'
        data = json.loads(path.read_text())
        vcm = data.pop('vcm')
        path.write_text(json.dumps(data))
        self.rehash()
        report = vehicle.report(preflight.verify_backup(self.folder))
        self.assertEqual(report['gateway'], 'not captured')
        for bad in (None, {}, dict(vcm, vin='bad'), dict(vcm, **{'100B': 'aa1'})):
            path.write_text(json.dumps(dict(data, vcm=bad)))
            self.rehash()
            with self.assertRaises(ValueError):
                preflight.load_snapshot(self.folder)

    def test_cafd_reason_distinguishes_id_revision_and_invalid(self):
        for svk, expected in ((SVK[:-1] + b'\x7c', 'revision changed'),
                              (SVK[:-4] + b'\x53' + SVK[-3:], 'identifier changed'),
                              (SVK[:-8], 'unverified target')):
            target = self.capture(svk=svk)
            plan = preflight.restore_plan(self.folder, target['folder'])
            self.assertEqual(plan['cafd_status'], expected)
            self.assertFalse(plan['can_restore'])

    def test_external_vehicle_xml_is_offline_and_never_merged(self):
        fa = self.root / 'order.xml'
        fa.write_text(f"""<faList><id><fa xmlns="http://bmw.com/2005/psdz.data.fa">
          <header vinLong="{VIN}"/><standardFA series="G020" typeKey="TEST" timeCriteria="0723"
          colourCode="000" fabricCode="TEST" faVersion="3"><saCodes><saCode>610</saCode>
          <saCode>6U3</saCode></saCodes></standardFA></fa></id></faList>""")
        svt = self.root / 'inventory.xml'
        svt.write_text("""<svt xmlns="http://bmw.com/2005/psdz.data.svt"><header/><standardSVT>
          <ecu baseVariant="TEST"><diagnosticAddresses><diagnosticAddress physicalOffset="99"/>
          </diagnosticAddresses><standardSVK><partIdentification><processClass>SWFL</processClass>
          <id>00000001</id><mainVersion>1</mainVersion><subVersion>2</subVersion>
          <patchVersion>3</patchVersion></partIdentification></standardSVK></ecu></standardSVT></svt>""")
        args = ['verify-backup', '--backup', str(self.folder), '--fa-xml', str(fa), '--svt-xml', str(svt)]
        with patch('socket.socket', side_effect=AssertionError), patch('sys.stderr', io.StringIO()), \
                patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(ssh_enable.main(args), 0)
            report = json.loads(out.getvalue())
            self.assertNotIn(VIN, out.getvalue())
            self.assertEqual(report['fa_xml']['fa']['saCodes'], ['610', '6U3'])
            self.assertTrue(report['fa_xml']['vin_matched'])
            self.assertFalse(report['svt_xml']['vin_matched'])
            self.assertEqual(report['svt_xml']['svt']['63']['parts'], ['SWFL 00000001_001.002.003'])
            self.assertFalse(report['can_restore'])
            with self.assertRaises(SystemExit):
                ssh_enable.main(['flash', '--fa-xml', str(fa)])
        self.assertNotIn('fa_xml', preflight.verify_backup(self.folder))
        original = fa.read_text()
        for bad in (original.replace(VIN, VIN[:-1] + '1'), '<!DOCTYPE fa>' + original,
                    original.replace('saCodes', 'unknown'), original[:-20], '<tal/>'):
            fa.write_text(bad)
            with self.assertRaises(ValueError):
                vehicle.read_xml(fa, 'fa', VIN)
        svt.write_text(svt.read_text().replace('99', '999'))
        with self.assertRaises(ValueError):
            vehicle.read_xml(svt, 'svt', VIN)

    def test_early_abort_leaves_no_snapshot(self):
        client = SimulatedMGU()
        svk = diag.read_svk(client)
        with self.assertRaisesRegex(ValueError, 'VIN'):
            preflight.backup(client, svk, self.root, vin=VIN[:-1] + '1')
        with patch.object(client, 'request', side_effect=hsfz.HsfzError('Timeout')):
            with self.assertRaises(hsfz.HsfzError):
                preflight.backup(client, svk, self.root)
        self.assertEqual(list(self.root.iterdir()), [self.folder])

    def test_incomplete_or_corrupt_folder(self):
        for name in (*preflight.FILES, 'SHA256SUMS'):
            with self.subTest(name=name):
                path = self.folder / name
                original = path.read_bytes()
                path.unlink()
                with self.assertRaises(ValueError):
                    preflight.verify_backup(self.folder)
                path.write_bytes(original + b'!')
                with self.assertRaises(ValueError):
                    preflight.restore_plan(self.folder)
                path.write_bytes(original)

    def test_rehashed_but_inconsistent_files(self):
        path = self.folder / 'backup.json'
        original = path.read_bytes()
        for change in ({'schema': 1}, {'coding': {}}, {'coding': {'3000': 'ab'}},
                       {'coding': {'3000': 'a'}}, {'coding': {'FFFF': 'aa'}},
                       {'cafd': 'none'}, {'vin_after': 'UNKNOWN'}, {'verified': 1},
                       {'svk': []}, {'out_of_range': None}, {'second_sha256': 'wrong'}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**json.loads(original), **change}), encoding='utf-8')
                self.rehash()
                with self.assertRaises(ValueError):
                    preflight.verify_backup(self.folder)
        path.write_bytes(original)
        (self.folder / 'coding_MGU.txt').write_bytes(b'3000: 1234')
        self.rehash()
        with self.assertRaisesRegex(ValueError, 'disagrees'):
            preflight.verify_backup(self.folder)

    def rehash(self):
        files = {name: (self.folder / name).read_bytes() for name in preflight.FILES}
        (self.folder / 'SHA256SUMS').write_bytes(preflight._checksums(files).encode('ascii'))

    def test_only_exact_out_of_range_is_a_gap(self):
        client = SimulatedMGU()
        frame = hsfz.T(hsfz.TYPE_DIAG, MGU, TESTER, b'\x7f\x22\x31')
        for frames in ([], [frame, frame], [hsfz.T(hsfz.TYPE_DIAG, 1, TESTER, frame.payload)]):
            with patch.object(client, 'request', return_value=frames), self.assertRaises(hsfz.HsfzError):
                preflight._read_did(client, MGU, 0x3000)
        for reply in ('7f2278', '7f2221', '7f2233', '7f1031', '623000', '623001ff', '7f223100'):
            frame = hsfz.T(hsfz.TYPE_DIAG, MGU, TESTER, bytes.fromhex(reply))
            with patch.object(client, 'request', return_value=[frame]), self.assertRaises(hsfz.HsfzError):
                preflight._read_did(client, MGU, 0x3000)

    def test_second_scan_catches_new_block(self):
        with patch.object(preflight, '_read_did', changing_reader(0x3100, None)):
            self.assertFalse(self.capture()['verified'])

    def test_invalid_cafd_or_empty_capture_cannot_be_a_source(self):
        for kwargs in ({'svk': SVK[:-8]}, {'svk': SVK + SVK[-8:]},
                       {'svk': SVK[:-3] + b'\xff' * 3}, {'coding': {}}):
            target = self.capture(**kwargs)
            self.assertFalse(target['verified'])
            with self.assertRaises(ValueError):
                preflight.restore_plan(target['folder'])
            plan = preflight.restore_plan(self.folder, target['folder'])
            self.assertFalse(plan['target_verified'])
            self.assertFalse(plan['can_restore'])

    def test_identity_change_and_sparse_diff(self):
        blocks = dict(CODING)
        del blocks[0x3001]
        blocks.update({0x3000: b'x', 0x3FFE: b'y'})
        other = self.capture(svk=SVK[:-1] + bytes([124]), coding=blocks, vin=VIN[:-1] + '1')
        plan = preflight.restore_plan(self.folder, other['folder'])
        self.assertEqual(plan['missing'], ['3001'])
        self.assertEqual(plan['additional'], ['3FFE'])
        self.assertEqual(plan['changed'], ['3000'])
        for reason in ('VIN mismatch', 'CAFD mismatch', 'SVK mismatch'):
            self.assertIn(reason, plan['blockers'])
        self.assertFalse(plan['can_restore'])

    def test_ncd_inspection_and_candidate_comparison(self):
        path = self.root / 'test.ncd'
        lines = [_srec('S0', b'\0\0' + SVK[-7:]),
                 _srec('S2', bytes.fromhex('30000011')),
                 _srec('S2', bytes.fromhex('3000012233')),
                 _srec('S2', bytes.fromhex('300100ff')),
                 _srec('S2', bytes.fromhex('310000aa')),
                 _srec('S5', b'\0\x04')]
        content = ('\r\n'.join(lines) + '\r\n\n').encode('ascii')
        path.write_bytes(content)
        with patch('socket.socket', side_effect=AssertionError), patch('sys.stdout', io.StringIO()) as out:
            self.assertEqual(ssh_enable.main(['inspect-ncd', '--ncd', str(path)]), 0)
            report = json.loads(out.getvalue())
            self.assertEqual(report['payload_bytes'], 5)
            self.assertEqual(report['s2_records'], 4)
            self.assertEqual(report['address_groups'], 3)
            self.assertFalse(report['can_restore'])
            self.assertNotIn('112233', out.getvalue())
            diff = ncd.inspect_ncd(path, self.folder)
            self.assertEqual(diff['identical'], 1)
            self.assertEqual(diff['changed'], ['3001'])
            self.assertEqual(diff['only_ncd'], ['3100'])
            self.assertIn('3FFF', diff['only_snapshot'])
        other = self.capture(svk=SVK[:-1] + bytes([124]))
        with self.assertRaisesRegex(ValueError, 'CAFD mismatch'):
            ncd.inspect_ncd(path, other['folder'])
        self.assertEqual(path.read_bytes(), content)

    def test_export_from_snapshot_alone_matches_expected_s_records(self):
        coding = {0x3000 + i: bytes(range(n)) for i, n in enumerate(ncd._LENGTHS_124)}
        coding[0x37FE] = b'unknown'
        svk = SVK[:-1] + bytes([124])
        source = self.capture(svk=svk, coding=coding)
        output = self.root / 'offline export.ncd'
        with patch('socket.socket', side_effect=AssertionError), patch.object(ssh_enable, 'Tool') as tool, \
                patch('sys.stdout', io.StringIO()) as out, patch('sys.stderr', io.StringIO()):
            before = set(self.root.rglob('*'))
            with patch('sys.stdout', io.StringIO()) as summary:
                self.assertEqual(ssh_enable.main(['verify-backup', '--backup', source['folder']]), 0)
                preview = json.loads(summary.getvalue())
            self.assertNotIn('folder', preview)
            self.assertFalse(preview['can_restore'])
            self.assertEqual(before, set(self.root.rglob('*')))
            check = preview['ncd_check']
            self.assertTrue(check['passed'])
            self.assertEqual(check['blocks'], 23)
            self.assertEqual(check['only_snapshot'], ['37FE'])
            args = ['export-ncd', '--backup', source['folder'], '--output', str(output)]
            self.assertEqual(ssh_enable.main(args), 0)
            report = json.loads(out.getvalue())
            self.assertEqual(check['sha256'], report['sha256'])
            self.assertEqual(report['payload_bytes'], 2968)
            self.assertEqual(report['identical'], 23)
            self.assertEqual(report['only_snapshot'], ['37FE'])
            self.assertFalse(report['can_restore'])
            with self.assertRaises(SystemExit):
                ssh_enable.main(['flash', '--output', str(output)])
            tool.assert_not_called()
        lines = [_srec('S0', b'\0\0' + svk[-7:])]
        for did in range(0x3000, 0x3017):
            for i in range(0, len(coding[did]), 32):
                address = (did * 256 + i).to_bytes(3, 'big')
                lines.append(_srec('S2', address + coding[did][i:i + 32]))
        lines.append(_srec('S5', (102).to_bytes(2, 'big')))
        expected = ('\r\n'.join(lines).upper() + '\r\n\n').encode('ascii')
        self.assertEqual(output.read_bytes(), expected)
        with self.assertRaises(FileExistsError):
            ncd.export_ncd(source['folder'], output)
        self.assertEqual(output.read_bytes(), expected)

    def test_export_refuses_unverified_or_unrecognized_layouts(self):
        output = self.root / 'refused.ncd'
        self.assertFalse(ncd.check_export(self.original)['passed'])
        self.assertFalse(ncd.check_export(self.capture(coding={}))['passed'])
        with self.assertRaisesRegex(ValueError, 'CAFD'):
            ncd.export_ncd(self.folder, output)
        svk = SVK[:-1] + bytes([124])
        complete = {0x3000 + i: bytes(n) for i, n in enumerate(ncd._LENGTHS_124)}
        for blocks in (complete, {**complete, 0x37FE: bytes(7), 0x3003: b'x'},
                       {**complete, 0x37FE: bytes(7), 0x3800: b'y'}):
            snapshot = self.capture(svk=svk, coding=blocks)
            self.assertFalse(ncd.check_export(snapshot)['passed'])
            with self.assertRaisesRegex(ValueError, 'DID set'):
                ncd.export_ncd(snapshot['folder'], output)
        (self.folder / 'SHA256SUMS').unlink()
        with self.assertRaisesRegex(ValueError, 'SHA256SUMS'):
            ncd.export_ncd(self.folder, output)
        self.assertFalse(output.exists())

    def test_cafd_revision_comparison_never_authorizes_restore(self):
        self.assertIsNone(preflight.restore_plan(self.folder)['same_cafd_revision'])
        for target, expected in ((self.original, True),
                                 (self.capture(svk=SVK[:-1] + bytes([124])), False),
                                 (self.capture(svk=SVK[:-3] + b'\xff' * 3), None),
                                 (self.capture(vin=VIN[:-1] + '1'), None)):
            plan = preflight.restore_plan(self.folder, target['folder'])
            self.assertIs(plan['same_cafd_revision'], expected)
            self.assertFalse(plan['can_restore'])

    def test_ncd_rejects_malformed_and_truncated_files(self):
        path = self.root / 'bad.ncd'
        header = _srec('S0', b'\0\0' + SVK[-7:])
        data = _srec('S2', bytes.fromhex('30000011'))
        end = _srec('S5', b'\0\x01')
        for lines in ([], [header, data], [header, data, data, end],
                      [header, data, data, _srec('S5', b'\0\x02')],
                      [header, _srec('S2', bytes.fromhex('300001ff')), end],
                      [header, _srec('S2', bytes.fromhex('200000ff')), end],
                      [header, data[:-2] + '00', end], [header, 'S2xx', end],
                      [header, data[:2] + '01' + data[4:], end],
                      [header, data, end, end], [_srec('S0', b'\0' * 9), data, end]):
            with self.subTest(lines=lines):
                path.write_bytes('\n'.join(lines).encode('ascii'))
                with self.assertRaises(ValueError):
                    ncd.inspect_ncd(path)

    def test_offline_cli_never_connects_or_opens_log(self):
        args = ['--backup', str(self.folder)]
        with patch('socket.socket', side_effect=AssertionError), patch.object(ssh_enable, 'Tool') as tool, \
                patch.object(ssh_enable, '_open_session_log') as log, \
                patch('sys.stdout', new_callable=io.StringIO) as out, patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(ssh_enable.main(['restore-plan', '--dry-run', *args, '--target', str(self.folder)]), 0)
            plan = json.loads(out.getvalue())
            self.assertTrue(plan['dry_run'])
            self.assertFalse(plan['can_restore'])
            self.assertEqual(plan['changed'], [])
            self.assertEqual(ssh_enable.main(['verify-backup', *args]), 0)
            (self.folder / 'SHA256SUMS').unlink()
            self.assertEqual(ssh_enable.main(['restore-plan', *args]), 1)
            with self.assertRaises(SystemExit):
                ssh_enable.main(['flash', '--dry-run'])
            tool.assert_not_called()
            log.assert_not_called()


if __name__ == '__main__':
    unittest.main()
