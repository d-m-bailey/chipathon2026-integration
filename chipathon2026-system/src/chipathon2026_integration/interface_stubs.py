"""Empty source interfaces derived from the resolved project DEF terminals."""
import re
from pathlib import Path

from .defparse import load_def
from .errors import ConfigError
from .fullchip import _group_verilog_names


def _identifier(name):
    return name if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_$]*', name) else '\\' + name + ' '


def write_interface_stubs(def_path: Path) -> tuple[Path, Path]:
    design = load_def(def_path)
    pins = list(design.pins.values())
    directions = {pin.name: pin.direction.lower() for pin in pins}
    declarations = []
    ordered_ports = []
    for name, bounds in sorted(_group_verilog_names(directions), key=lambda group: group[0]):
        members = [name] if bounds is None else [f'{name}[{i}]' for i in range(bounds[0], bounds[1] - 1, -1)]
        ordered_ports.extend(members)
        kinds = {directions[member] for member in members}
        if len(kinds) != 1 or not kinds <= {'input', 'output', 'inout'}:
            raise ConfigError(f'inconsistent or unsupported DEF directions for {name!r}')
        width = '' if bounds is None else f' [{bounds[0]}:{bounds[1]}]'
        declarations.append(f'  {next(iter(kinds))}{width} {_identifier(name)}')
    verilog = '// Interface stub generated from ' + def_path.name + '\n'
    verilog += f'module {_identifier(design.name)} (\n' + ',\n'.join(declarations) + '\n);\nendmodule\n'
    spice = '* Interface stub generated from ' + def_path.name + '\n'
    spice += f'.subckt {design.name}\n'
    line = '+'
    for name in ordered_ports:
        candidate = line + ' ' + name
        if line != '+' and len(candidate.encode('utf-8')) > 80:
            spice += line + '\n'
            line = '+ ' + name
        else:
            line = candidate
    if line != '+':
        spice += line + '\n'
    spice += f'.ends {design.name}\n'
    v_path = def_path.with_name(def_path.stem + '_stub.v')
    spice_path = def_path.with_name(def_path.stem + '_stub.spice')
    v_path.write_text(verilog, encoding='utf-8')
    spice_path.write_text(spice, encoding='utf-8')
    return v_path, spice_path
