"""Compare original top-source ports to the canonical project DEF interface."""
from collections import Counter
from itertools import product
import ast
import glob
import os
from pathlib import Path
import re

from .constants import IO_CELLS, CELL_PROJECT_TERMINALS
from .errors import ConfigError
from .lvs import VARIABLE_RE, load_lvs_config
from .virtual_def import _project_pin_name, _project_terminal_name, resolve_layout_text_case
from .fullchip_lvs import _flatten_project_lvs_config, _verilog_port_interface, _spice_ports, _as_list
from .paths import LVS_ROOT
from .package_lvs import SPICE_INCLUDE


def expected_ports(pins, layout_texts):
    names = []
    bases = {}
    aliases = []
    for pin in pins:
        start = len(names)
        if pin.pad_type in ('power', 'ground', 'analog'):
            names.append(_project_pin_name(pin.name))
        else:
            names.extend(_project_terminal_name(pin.pad_type, pin.name, terminal)
                         for terminal in CELL_PROJECT_TERMINALS[IO_CELLS[pin.pad_type]])
        for name in names[start:]:
            bases[name] = pin.name
        if pin.pad_type in ('bidirectional', 'bidirectional_24ma'):
            aliases.append(_project_terminal_name(pin.pad_type, pin.name, 'A'))
    if len(names) != len(set(names)):
        raise ConfigError('duplicate names in the generated DEF interface')
    return set(resolve_layout_text_case(names, layout_texts, base_names=bases, output_aliases=aliases).values())


def integer(expression, parameters, stack=()):
    node = ast.parse(expression, mode='eval').body
    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.Name) and node.id in parameters and node.id not in stack:
            return integer(parameters[node.id], parameters, (*stack, node.id))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return visit(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        if isinstance(node, ast.BinOp):
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Add): return left + right
            if isinstance(node.op, ast.Sub): return left - right
            if isinstance(node.op, ast.Mult): return left * right
            if isinstance(node.op, (ast.Div, ast.FloorDiv)): return left // right
        raise ConfigError(f'unsupported Verilog port range expression {expression!r}')
    return visit(node)


def verilog_ports(text, top):
    interface = _verilog_port_interface(text, top)
    if interface is None:
        return [] if re.search(rf'\bmodule\s+{re.escape(top)}\s*;', text) else None
    clean = re.sub(r'/\*.*?\*/|//[^\n]*', '', text, flags=re.S)
    selected = re.search(rf'\bmodule\s+{re.escape(top)}\b(.*?)\bendmodule\b', clean, re.S)
    parameters = {}
    for declaration in re.finditer(r'\b(?:parameter|localparam)\b([^;]+)', selected.group(1)):
        parameters.update(re.findall(r'([A-Za-z_]\w*)\s*=\s*([^,;)]+)', declaration.group(1)))
    result = []
    for name, _direction, _signed, packed in interface:
        ranges = re.findall(r'\[([^:\]]+):([^\]]+)\]', packed)
        indices = []
        for high, low in ranges:
            high, low = integer(high.strip(), parameters), integer(low.strip(), parameters)
            if abs(high-low) > 100000:
                raise ConfigError('Verilog port range is too large')
            indices.append(range(min(high,low), max(high,low)+1))
        size = 1
        for values in indices:
            size *= len(values)
        if size > 100000:
            raise ConfigError('Verilog port has too many bits')
        result.extend(name + ''.join(f'[{index}]' for index in bits) for bits in product(*indices))
    return result


def source_port_errors(record, info, info_path, pins, layout_texts, tech_pdk=None, project_def_root=None, project_defs=None):
    try:
        root = Path(record.fields.get('project_root', info_path.parent)).resolve()
        reference = record.fields.get('lvs_config') or info.get('project', {}).get('lvs_config')
        if not reference:
            raise ConfigError('LVS configuration is missing')
        reference = reference.replace('${UPRJ_ROOT}/', '').replace('$UPRJ_ROOT/', '')
        config_path = Path(reference)
        if not config_path.is_absolute(): config_path = root / config_path
        tech = Path(tech_pdk or Path(os.environ.get('PDK_ROOT', '/foss/pdks')) / os.environ.get('PDK', 'gf180mcuD'))
        config = _flatten_project_lvs_config(load_lvs_config(config_path), config_path,
            team=record.team, team_root=root, lvs_root=Path(os.environ.get('LVS_ROOT', LVS_ROOT)),
            pdk_root=tech.parent, pdk=tech.name)
        environment = {**os.environ, **config, 'UPRJ_ROOT': str(root),
                       f'{record.team.upper()}_ROOT': str(root), 'PDK_ROOT': str(tech.parent), 'PDK': tech.name,
                       'LVS_ROOT': os.environ.get('LVS_ROOT', str(LVS_ROOT))}
        def expand(value):
            for _ in range(100):
                unresolved = []
                def replace(match):
                    name = match.group('braced') or match.group('plain')
                    item = environment.get(name)
                    if not isinstance(item, (str, int, float)):
                        unresolved.append(name)
                        return match.group(0)
                    return str(item)
                updated = VARIABLE_RE.sub(replace, value)
                if unresolved: raise ConfigError('unresolved source variable(s): ' + ', '.join(unresolved))
                if updated == value:
                    if VARIABLE_RE.search(value): raise ConfigError('cyclic source variable')
                    return value
                value = updated
            raise ConfigError('cyclic source variable')
        top = expand(str(config.get('TOP_SOURCE', '')))
        if not top: raise ConfigError('TOP_SOURCE is missing')
        expected = expected_ports(pins, layout_texts)
        if project_defs or project_def_root is not None:
            from .defparse import load_def
            defs = list(map(Path, project_defs)) if project_defs else sorted(
                (Path(project_def_root) / record.team / 'project_defs').glob('*/*.def'))
            if not defs: raise ConfigError(f'generated project DEF missing for {record.team}')
            expected = {pin.net for pin in load_def(defs[0]).pins.values()}
            for path in defs[1:]:
                other = {pin.net for pin in load_def(path).pins.values()}
                if other != expected:
                    raise ConfigError(f'generated project DEF variants disagree on net names: {path.name} vs {defs[0].name}, '
                                      f'missing {sorted(expected-other)!r}, extra {sorted(other-expected)!r}')
        found = []
        for key in ('LVS_SPICE_FILES', 'LVS_VERILOG_FILES'):
            visited = set()
            def read(reference, parent):
                path = Path(expand(reference)).expanduser()
                pattern = str(path if path.is_absolute() else parent / path)
                paths = sorted(glob.glob(pattern)) if glob.has_magic(pattern) else [pattern]
                for value in paths:
                    path = Path(value).resolve()
                    if path in visited: continue
                    visited.add(path)
                    try:
                        text = path.read_text()
                    except FileNotFoundError:
                        continue
                    if key == 'LVS_SPICE_FILES':
                        ports = _spice_ports(re.sub(r';[^\n]*|\s+\$[ \t]+[^\n]*', '', text), top)
                        if ports is not None:
                            ports = ports[:next((i for i, token in enumerate(ports)
                                if '=' in token or token.casefold() == 'params:'), len(ports))]
                        includes = []
                        for match in SPICE_INCLUDE.finditer(text):
                            value = match.group('double') or match.group('single') or match.group('bare')
                            if (match.group('kind').casefold() == 'lib' and match.group('bare')
                                    and not re.split(r'[;$]', match.group('tail'), maxsplit=1)[0].strip()
                                    and not any(char in value for char in '/.$')):
                                continue
                            includes.append(value)
                    else:
                        ports = verilog_ports(text, top)
                        includes = re.findall(r'(?m)^\s*`include\s+"([^"\n]+)"', re.sub(r'/\*.*?\*/|//[^\n]*', '', text, flags=re.S))
                    if ports is not None: found.append((path, ports))
                    for include in includes: read(include, path.parent)
            for reference in _as_list(config.get(key), key):
                if reference.strip(): read(reference, root)
        if not found: raise ConfigError(f'TOP_SOURCE {top!r} not found in configured source files')
        errors = []
        for path, ports in found:
            missing, extra = sorted(expected-set(ports)), sorted(set(ports)-expected)
            duplicates = sorted(name for name,count in Counter(ports).items() if count > 1)
            for label, names in [('missing DEF nets',missing), ('extra ports',extra), ('duplicate ports',duplicates)]:
                if names: errors.append(f'source netlist {top} ({path.name}): {label}: ' + ', '.join(names))
        return errors
    except (ConfigError, OSError, ValueError, KeyError, TypeError, SyntaxError, ZeroDivisionError) as exc:
        return [f'source netlist port validation failed: {exc}']
