"""Offline dependency report from two local source trees. Never run build/install hooks."""
import argparse
import json
from pathlib import Path
import re

from .preflight import _unique_keys

STORE = 'robertn_store'
MAPS = 'robertn_waze_cluster'
STORE_TOOLS = {'mgu-deploy', 'mgu-updater', 'mgu-python', 'mgu-render',
               'mgu-store-fonts', 'mgu-store-guard'}
MAP_TOOLS = {'cluster-render', 'waze-on-cluster'}


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value):
        raise ValueError('Expected an x.y.z version')
    return tuple(map(int, value.split('.')))


def _read(path):
    data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_keys)
    if not isinstance(data, dict):
        raise ValueError('Invalid manifest: %s' % path)
    return data


def maps_plan(store, apps, hmi):
    """Select just the two apps and the reviewed transitive requires entries."""
    if hmi not in ('ID7', 'ID8'):
        raise ValueError('Select ID7 or ID8')
    selected = {}
    visiting = set()

    def visit(name, minimum):
        if name in visiting:
            raise ValueError('Dependency cycle: ' + name)
        if name not in selected:
            if name in STORE_TOOLS or name == STORE:
                root = Path(store)
            elif name in MAP_TOOLS or name == MAPS:
                root = Path(apps)
            else:
                raise ValueError('Unreviewed dependency: ' + name)
            visiting.add(name)
            if name in (STORE, MAPS):
                folder = root / 'apps' / name
                meta = _read(folder / 'mgu-app.json')
                release = _read(folder / 'release.json')
                if not release.get('requires'):
                    raise ValueError('Missing app dependencies: ' + name)
                if 'mguHmi' not in release:
                    release['mguHmi'] = _read(folder / 'package/package.json').get('mguHmi')
            else:
                folder = root / 'deploy' if name == 'mgu-deploy' else root / 'native' / name
                meta = release = _read(folder / 'component.json')
                if meta.get('kind') != 'tool':
                    raise ValueError('Expected tool: ' + name)
            if meta.get('id') != name:
                raise ValueError('Manifest ID mismatch: ' + name)
            supported = release.get('mguHmi', ['ID7', 'ID8'])
            if not isinstance(supported, list) or hmi not in supported or release.get('mguNeeds'):
                raise ValueError('Unsupported HMI or capability requirement: ' + name)
            requirements = release.get('requires', {})
            if not isinstance(requirements, dict):
                raise ValueError('Invalid requirements: ' + name)
            for dep, version in requirements.items():
                visit(dep, version)
            visiting.remove(name)
            selected[name] = meta.get('version')
        if _version(selected[name]) < _version(minimum):
            raise ValueError('Dependency too old: ' + name)

    visit(STORE, '0.0.0')
    visit(MAPS, '0.0.0')
    return {'dry_run': True, 'hmi': hmi, 'components': selected}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('store', help='local mgu-store checkout')
    parser.add_argument('apps', help='local idrive-apps checkout')
    parser.add_argument('--hmi', choices=['ID7', 'ID8'], required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(maps_plan(args.store, args.apps, args.hmi), indent=2))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
