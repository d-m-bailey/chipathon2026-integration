"""Generate independent project LVS configs without integrated chip artifacts."""
from __future__ import annotations
import json
import os
import subprocess
from pathlib import Path

from .errors import IntegrationError
from .fullchip import file_sha256, json_dump
from .fullchip_lvs import (_flatten_project_lvs_config, _rewrite_project_root,
                          _rewrite_project_layout_file, _rewrite_source, _as_list,
                          SOURCE_KEYS, ensure_lvs_root, _prepare_lvs_source,
                          _prepare_external_sram_sources)
from .lvs import resolve_project_data, load_lvs_config
from .paths import LVS_ROOT


def generate_standalone_configs(data_root: Path, teams, output: Path, *, lvs_root=None,
                                pdk_root=None, pdk=None):
    """Retain originals; record per-project errors without blocking other projects."""
    lvs_root = Path(lvs_root or LVS_ROOT).resolve()
    pdk_root = Path(pdk_root or os.environ.get('PDK_ROOT', '/foss/pdks')).resolve()
    pdk = pdk or os.environ.get('PDK', 'gf180mcuD')
    projects = {}
    tools_ready = False
    for team in sorted(set(teams)):
        directory = output / team
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / 'lvs_config.json'
        try:
            info_path, original_path, gds = resolve_project_data(data_root, team)
            original = load_lvs_config(original_path)
            if '$LVS_ROOT' in json.dumps(original) or '${LVS_ROOT}' in json.dumps(original):
                if not tools_ready:
                    ensure_lvs_root(lvs_root)
                    tools_ready = True
            original = _flatten_project_lvs_config(original, original_path, team=team,
                team_root=data_root / team, lvs_root=lvs_root, pdk_root=pdk_root, pdk=pdk)
            modified = {f'{team.upper()}_ROOT': str((data_root / team).resolve())}
            modified.update({key: (_rewrite_project_layout_file(value, original, team.upper())
                                   if key == 'LAYOUT_FILE' else _rewrite_project_root(value, team.upper()))
                             for key, value in original.items()})
            modified[f'{team.upper()}_ROOT'] = str((data_root / team).resolve())
            sources = []
            transformations = []
            for key in SOURCE_KEYS:
                if key in original:
                    modified[key] = []
                    for value in _as_list(original[key], key):
                        reference = _rewrite_source(value, original, team, data_root / team)
                        prefix = f'${team.upper()}_ROOT/'
                        if reference.startswith(prefix):
                            relative = reference[len(prefix):]
                            source = data_root / team / relative
                            sources.append(source)
                            if key == 'LVS_SPICE_FILES':
                                prepared, transformation = _prepare_lvs_source(source, directory / 'sources' / relative)
                                if transformation:
                                    reference = str(prepared.resolve())
                                    sources.append(prepared)
                                    transformations.append(transformation)
                        elif key == 'LVS_SPICE_FILES':
                            external_sources = _prepare_external_sram_sources(
                                value, original, directory / 'sources', lvs_root=lvs_root,
                                pdk_root=pdk_root, pdk=pdk, build_root=directory)
                            if external_sources:
                                for source, prepared, transformation in external_sources:
                                    modified[key].append(str(prepared.resolve()))
                                    sources.extend((source, prepared))
                                    if transformation:
                                        transformations.append(transformation)
                                continue
                        modified[key].append(reference)
            modified.update(LVS_ROOT=str(lvs_root), PDK_ROOT=str(pdk_root), PDK=pdk)
            json_dump(target, modified)
            projects[team] = {'status': 'ready', 'config': str(target), 'gds_file': str(gds.resolve()),
                              'original_config': str(original_path.resolve()), 'source_transformations': transformations,
                              'hashes': {str(path.resolve()): file_sha256(path)
                                         for path in (info_path, original_path, gds, *sources)}}
        except (IntegrationError, OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
            target.unlink(missing_ok=True)
            projects[team] = {'status': 'error', 'error': str(exc)}
    manifest = {'data_root': str(data_root.resolve()), 'projects': projects}
    output.mkdir(parents=True, exist_ok=True)
    json_dump(output / 'manifest.json', manifest)
    return manifest
