"""Small synthetic source manifests. No Store, SSH, packages or vehicle needed."""
import json
from pathlib import Path
import tempfile
import unittest

from mgu7.maps_plan import MAPS, STORE, maps_plan


class MapsPlanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name, 'store')
        self.apps = Path(tmp.name, 'apps')
        for root, name, dep in ((self.store, STORE, 'mgu-deploy'), (self.apps, MAPS, 'waze-on-cluster')):
            folder = root / 'apps' / name
            folder.mkdir(parents=True)
            (folder / 'mgu-app.json').write_text(json.dumps({'id': name, 'version': '1.0.0'}))
            release = {'requires': {dep: '1.0.0'}, 'mguHmi': ['ID7', 'ID8']}
            (folder / 'release.json').write_text(json.dumps(release))
        self.tool(self.store / 'deploy', 'mgu-deploy')
        self.tool(self.apps / 'native/cluster-render', 'cluster-render')
        self.waze = self.apps / 'native/waze-on-cluster'
        self.tool(self.waze, 'waze-on-cluster', requires={'cluster-render': '1.2.0', 'mgu-deploy': '1.1.0'})

    def tool(self, folder, name, **options):
        folder.mkdir(parents=True, exist_ok=True)
        meta = {'id': name, 'version': '1.10.0', 'kind': 'tool', **options}
        (folder / 'component.json').write_text(json.dumps(meta))

    def test_only_required_components_in_dependency_order(self):
        self.tool(self.store / 'native/mgu-uplink', 'mgu-uplink')
        for hmi in ('ID7', 'ID8'):
            plan = maps_plan(self.store, self.apps, hmi)
            self.assertTrue(plan['dry_run'])
            self.assertEqual(list(plan['components']),
                             ['mgu-deploy', STORE, 'cluster-render', 'waze-on-cluster', MAPS])

    def test_reject_unsupported_or_unreviewed_manifests(self):
        for invalid in ({'requires': {'../extra': '1.0.0'}}, {'requires': {MAPS: '1.0.0'}},
                        {'requires': {'mgu-deploy': '1.11.0'}}, {'mguHmi': ['ID8']},
                        {'version': 'latest'}, {'kind': 'app'}):
            with self.subTest(invalid=invalid):
                self.tool(self.waze, 'waze-on-cluster', **invalid)
                with self.assertRaises(ValueError):
                    maps_plan(self.store, self.apps, 'ID7')
