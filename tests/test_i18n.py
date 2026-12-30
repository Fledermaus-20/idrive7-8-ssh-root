"""Offline presentation checks. No ENET/SSH calls or vehicle writes."""
import ast
import json
from pathlib import Path
import queue
import re
import string
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from i18n import Translator
import gui


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tr = Translator()

    def test_default_english_and_unknown_fallback(self):
        self.assertEqual(self.tr.language, 'en')
        raw = '[12:34:56] SSH OK as root: uid=0(root)\n'
        self.assertEqual(self.tr.log(raw), raw)
        self.tr.select('zh-CN')
        self.assertEqual(self.tr.t('Uncatalogued error'), 'Uncatalogued error')
        self.assertEqual(self.tr.log('RAW 31 02 A0 FD\n'), 'RAW 31 02 A0 FD\n')

    def test_logs_preserve_raw_data_and_timestamp(self):
        self.tr.select('zh-CN')
        for raw, expected in [
            ('[12:34:56] Found gateway 169.254.1.2 | VIN: TESTVIN1234567890\n', '找到网关 169.254.1.2 | VIN：TESTVIN1234567890'),
            ('[12:34:56] SSH connection failed: C:\\keys\\my.key\n', 'SSH 连接失败：C:\\keys\\my.key'),
            ('[12:34:56] MGU SSH port 22 is not open (25 ms).\n', 'MGU SSH 22 端口未开放（25 毫秒）。'),
            ('[12:34:56] Status: debug/SSH-open state is ON\n', '调试/SSH 开启状态：开启'),
        ]:
            translated = self.tr.log(raw)
            self.assertIn(expected, translated)
            self.assertIn('[12:34:56] [EN] ' + raw[len('[12:34:56] '):], translated)
        self.assertEqual(self.tr.log('C:\\keys\\ON\\id_rsa\n'), 'C:\\keys\\ON\\id_rsa\n')

    def test_placeholders_and_all_log_templates(self):
        self.tr.select('zh-CN')
        data = self.tr.catalogs['zh-CN']
        formatter = string.Formatter()
        for source, translated in data['strings'].items():
            self.assertEqual(re.findall(r'%[sd]', source), re.findall(r'%[sd]', translated), source)
        for item in data['logs']:
            fields = [field for _, field, _, _ in formatter.parse(item['source']) if field is not None]
            targets = [field for _, field, _, _ in formatter.parse(item['translation']) if field is not None]
            self.assertEqual(fields, [str(i) for i in range(len(fields))])
            self.assertEqual(sorted(fields), sorted(targets))
            values = ['VALUE' + f for f in fields]
            raw = item['source'].format(*values)
            rendered = self.tr.log(raw + '\n')
            self.assertIn(item['translation'].format(*values), rendered)
            self.assertIn('[EN] ' + raw + '\n', rendered)

    def test_future_language_discovered(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'xx.json').write_text(json.dumps({'name': 'Example', 'strings': {'Enable':'Example enable'}}))
            tr = Translator(directory)
            self.assertEqual(tr.language, 'en')
            tr.select('xx')
            self.assertEqual(tr.t('Enable'), 'Example enable')
            with self.assertRaises(ValueError): tr.select('unknown')

    def test_fragmented_prints(self):
        q = queue.Queue()
        writer = gui._QueueWriter(q)
        writer.write('SSH OK as root:')
        writer.write(' ')
        writer.write('uid=0(root)')
        self.assertTrue(q.empty())
        writer.write('\npartial')
        self.assertEqual(q.get_nowait(), 'SSH OK as root: uid=0(root)\n')
        writer.flush()
        self.assertEqual(q.get_nowait(), 'partial')


class GuiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.logs = Path(tmp.name, 'data', 'logs')
        here = patch.object(gui, 'HERE', tmp.name)
        here.start()
        self.addCleanup(here.stop)
        self.start_gui()

    def start_gui(self):
        self.root = gui.tk.Tk()
        self.root.withdraw()
        self.app = gui.App(self.root)

    def tearDown(self):
        self.root.destroy()

    def select(self, name):
        self.app.language.set(name)
        self.app._change_language()
        self.root.update_idletasks()

    def test_log_written_live_drained_on_close_and_unique_per_launch(self):
        first, = self.logs.glob('*.log')
        self.assertIn(first.name, self.app.log_label.cget('text'))
        self.app._append('Scanning for an ENET gateway…\n')
        self.app.q.put('Checking debug/SSH state...\n')
        self.app._drain()
        self.select('简体中文')
        live = first.read_text(encoding='utf-8')
        self.assertIn('Scanning for an ENET gateway…', live)
        self.assertEqual(live.count('Checking debug/SSH state...'), 1)
        self.app.q.put('[inspect-ncd finished, exit 0]\n')
        self.root.destroy()
        self.start_gui()
        self.app._append('second session\n')
        second, = set(self.logs.glob('*.log')) - {first}
        saved = first.read_text(encoding='utf-8')
        self.assertIn('[inspect-ncd finished, exit 0]', saved)
        self.assertIn('GUI closed', saved)
        self.assertNotIn('second session', saved)
        self.assertIn('second session', second.read_text(encoding='utf-8'))

    def test_gui_log_falls_back_when_app_directory_is_not_writable(self):
        self.root.destroy()
        fallback = self.logs.parent / 'alternate'
        with patch.object(gui, 'HERE', str(next(self.logs.glob('*.log')))), \
                patch.object(gui.os.path, 'expanduser', return_value=str(fallback)):
            self.start_gui()
        self.assertEqual(Path(self.app.log_dir), fallback)
        self.assertTrue(list(fallback.glob('*.log')))

    def test_log_failure_is_visible_and_console_keeps_working(self):
        with patch.object(self.app._gui_log, 'write', side_effect=OSError('disk full')):
            self.app._append('still visible\n')
        self.assertIn('disk full', self.app.log_label.cget('text'))
        self.assertIn('still visible', self.app.out.get('1.0', 'end'))

    def test_switch_preserves_inputs_busy_state_and_history(self):
        app = self.app
        app.vin.set('TESTVIN1234567890')
        app.gateway.set('169.254.1.2')
        app.mgu_ip.set('169.254.2.3')
        app.arch.set('id8-bcp')
        app.disable_debug.set(False)
        app.unique_key.set(True)
        args = app._common_args() + app._persist_args()
        app._append('Checking debug/SSH state...\n')
        app._busy(True)
        self.select('简体中文')
        self.assertEqual(app.btn_enable.cget('text'), '启用 SSH')
        self.assertEqual(self.root.title(), 'MGU iDrive SSH Tool')
        text = app.out.get('1.0', 'end-1c')
        self.assertIn('正在检查调试/SSH 状态', text)
        self.assertEqual(text, app.i18n.log('Checking debug/SSH state...\n'))
        self.assertEqual(app.status.cget('text'), '正在处理…')
        self.assertIn('disabled', app.btn_enable.state())
        self.assertEqual(args, app._common_args() + app._persist_args())
        self.select('English')
        self.assertEqual(app.btn_enable.cget('text'), 'Enable')
        self.assertEqual(self.root.title(), 'MGU iDrive SSH Tool')
        self.assertEqual(app.out.get('1.0', 'end').strip(), 'Checking debug/SSH state...')

    def test_catalog_credits_never_render(self):
        marker = 'TRANSLATOR_CREDIT_MUST_STAY_IN_README'
        for catalog in self.app.i18n.catalogs.values():
            catalog['translator'] = marker
            catalog['title_credit'] = marker
            catalog.setdefault('strings', {})['MGU iDrive SSH Tool'] = marker
        self.assertEqual(self.app.out.get('1.0', 'end-1c'), '')
        for language in ('简体中文', 'English', '简体中文'):
            self.select(language)
            self.assertEqual(self.root.title(), 'MGU iDrive SSH Tool')
            self.assertEqual(self.app.out.get('1.0', 'end-1c'), '')
            pending = [self.root]
            while pending:
                widget = pending.pop()
                pending.extend(widget.winfo_children())
                if 'text' in widget.keys():
                    self.assertNotIn(marker, str(widget.cget('text')))

    def test_buttons_send_identical_actions_in_both_languages(self):
        for language in ('English', '简体中文'):
            self.select(language)
            self.app.vin.set('TESTVIN1234567890')
            self.app._on_variant(gui.VARIANT_CHOICES[0][1])  # user picks ID7
            self.assertEqual(self.app.arch.get(), 'id7')
            with patch.object(self.app, '_run') as run, patch.object(gui.messagebox, 'askyesno', return_value=True) as confirm:
                self.app.do_enable()
                self.assertEqual(run.call_args.args[0], ['enable','--persist','--no-unique-key','--yes','--vin','TESTVIN1234567890','--gateway','auto','--arch','id7'])
                self.app.do_flash()
                self.assertEqual(run.call_args.args[0][0], 'flash')
                self.assertIn('TESTVIN1234567890', confirm.call_args.args[1])
                self.app.do_disable()
                self.assertEqual(run.call_args.args[0][0], 'disable')
            self.app.vin.set('')
            with patch.object(gui.messagebox,'showerror') as error, patch.object(self.app,'_run') as run:
                self.app.do_flash()
                error.assert_called_once()
                run.assert_not_called()

    def test_flash_blocked_until_a_variant_is_chosen(self):
        # No silent ID7 default: flashing the wrong variant bricks the unit into
        # programming mode (issue #47), so flash/fix-key must refuse until the
        # user picks one, and _common_args must not inject an --arch.
        self.app.vin.set('TESTVIN1234567890')
        self.assertEqual(self.app.arch.get(), '')
        self.assertNotIn('--arch', self.app._common_args())
        for action in (self.app.do_flash, self.app.do_fix_key):
            with patch.object(gui.messagebox, 'showerror') as error, patch.object(self.app, '_run') as run:
                action()
                error.assert_called_once()
                run.assert_not_called()
        # once a variant is chosen, _common_args carries it through
        self.app._on_variant(gui.VARIANT_CHOICES[1][1])  # ID8 BDC3
        self.assertEqual(self.app._common_args()[-2:], ['--arch', 'id8-bdc3'])

    def test_preflight_visible_in_small_window_and_disabled_when_busy(self):
        self.root.geometry("820x480")
        self.root.deiconify()
        self.root.update_idletasks()
        buttons = self.app.preflight_buttons
        self.assertEqual(len(buttons), 6)
        for button in buttons:
            self.assertTrue(button.winfo_ismapped())
            self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                 self.root.winfo_rootx() + self.root.winfo_width())
        self.assertTrue(self.app.out.winfo_ismapped())
        self.app._busy(True)
        self.select('简体中文')
        self.assertEqual(buttons[3].cget('text'), '检查 NCD…')
        self.assertTrue(all('disabled' in button.state() for button in buttons))
        self.app._busy(False)
        self.assertTrue(all('disabled' not in button.state() for button in buttons))

    def test_preflight_buttons_keeps_offline_actions_separate(self):
        with patch.object(self.app, '_run') as run, patch.object(
                gui.filedialog, 'askdirectory', side_effect=['before', 'before', 'after', '']):
            self.app.preflight_buttons[0].invoke()
            self.assertEqual(run.call_args.args[0][0], 'preflight')
            self.app.preflight_buttons[1].invoke()
            self.assertEqual(run.call_args.args[0], ['verify-backup', '--backup', 'before'])
            self.app.preflight_buttons[2].invoke()
            self.assertEqual(run.call_args.args[0], ['restore-plan', '--backup', 'before', '--target', 'after'])
            self.app.preflight_buttons[2].invoke()
            self.assertEqual(run.call_count, 3)

    def test_ncd_buttons_uses_only_selected_local_paths(self):
        with patch.object(self.app, '_run') as run, patch.object(
                gui.filedialog, 'askopenfilename', side_effect=['car.ncd', 'car.ncd', '']), patch.object(
                gui.filedialog, 'askdirectory', return_value='before') as folder:
            self.app.preflight_buttons[3].invoke()
            self.assertEqual(run.call_args.args[0], ['inspect-ncd', '--ncd', 'car.ncd'])
            folder.assert_not_called()
            self.app.preflight_buttons[4].invoke()
            self.assertEqual(run.call_args.args[0], ['inspect-ncd', '--ncd', 'car.ncd', '--backup', 'before'])
            self.app.preflight_buttons[4].invoke()
            self.assertEqual(run.call_count, 2)

    def test_export_button_selects_snapshot_and_new_file_only(self):
        with patch.object(self.app, '_run') as run, patch.object(
                gui.filedialog, 'askdirectory', return_value='before'), patch.object(
                gui.filedialog, 'asksaveasfilename', side_effect=['out.ncd', '']):
            self.app.preflight_buttons[5].invoke()
            self.assertEqual(run.call_args.args[0], ['export-ncd', '--backup', 'before', '--output', 'out.ncd'])
            self.app.preflight_buttons[5].invoke()
            self.assertEqual(run.call_count, 1)

    def test_backup_report_and_local_equipment_view(self):
        report = gui.vehicle.report(dict(taken='2026-01-01', verified=True, issues=[],
                                         coding={'3000': '00'}, cafd='none', svk=[]))
        output = self.app._show_report(report, 'TEST')
        contents = output.get('1.0', 'end')
        self.assertIn('Missing', contents)
        self.assertIn('MGU scan', contents)
        window = output.winfo_toplevel()
        buttons = {child.cget('text'): child for frame in window.winfo_children()
                   for child in frame.winfo_children() if isinstance(child, gui.ttk.Button)}
        self.assertNotIn('Export NCD…', buttons)
        ref = {'vin_matched': True, 'fa': {'saCodes': ['TEST_SA']}}
        with patch.object(gui.filedialog, 'askopenfilename', return_value='local.xml'), \
                patch.object(gui.vehicle, 'read_xml', return_value=ref) as read:
            buttons['Open FA XML…'].invoke()
            read.assert_called_once_with('local.xml', 'fa', 'TEST')
        self.assertIn('TEST_SA', output.get('1.0', 'end'))
        self.assertNotIn('TEST_SA', next(self.logs.glob('*.log')).read_text(encoding='utf-8'))
        comparison = self.app._show_report(dict(source_report=report, target_report=report,
            cafd_status='same revision', missing=[], additional=[], changed=['3000'],
            blockers=['SWFL mismatch']), None)
        self.assertIn('SWFL mismatch', comparison.get('1.0', 'end'))
        self.assertIn('3000', comparison.get('1.0', 'end'))

    def test_report_export_uses_checked_folder_and_suggests_cafd_name(self):
        report = gui.vehicle.report(dict(taken='2026-01-01', verified=True, issues=[],
                                         coding={}, cafd='CAFD 00003E52_008.010.124', svk=[]))
        report.update(folder='before', ncd_check=dict(passed=True, blocks=23, payload_bytes=2968,
                                                      only_snapshot=['37FE']))
        view = self.app._show_report(report, 'TEST')
        self.assertIn('37FE', view.get('1.0', 'end'))
        button, = (child for frame in view.winfo_toplevel().winfo_children()
                   for child in frame.winfo_children() if isinstance(child, gui.ttk.Button)
                   and child.cget('text') == 'Export NCD…')
        with patch.object(self.app, '_run') as run, patch.object(gui.filedialog, 'askdirectory') as pick, \
                patch.object(gui.filedialog, 'asksaveasfilename', return_value='out.ncd') as save:
            button.invoke()
            pick.assert_not_called()
            self.assertEqual(save.call_args.kwargs['initialfile'], 'CAFD_00003E52_008_010_124.ncd')
            self.assertEqual(run.call_args.args[0], ['export-ncd', '--backup', 'before', '--output', 'out.ncd'])

    def test_ui_catalog_coverage(self):
        catalog = self.app.i18n.catalogs['zh-CN']['strings']
        for _, source in self.app._labels:
            self.assertIn(source, catalog)
        tree = ast.parse(Path(gui.__file__).read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Attribute) and node.func.attr == 't':
                if node.args and isinstance(node.args[0], ast.Constant):
                    self.assertIn(node.args[0].value, catalog)


if __name__ == '__main__':
    unittest.main()
