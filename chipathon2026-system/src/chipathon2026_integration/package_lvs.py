"""Create a relocatable archive of an LVS configuration's file dependencies."""
from __future__ import annotations

import argparse
import glob
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import tarfile
import tempfile

from .errors import IntegrationError, ConfigError

VARIABLE_RE = re.compile(r'\$(?:\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|(?P<plain>[A-Za-z_][A-Za-z0-9_]*))')


def load_lvs_config(path):
    # Keep the standalone archiver independent of optional YAML dependencies.
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ConfigError(f'{path}: LVS configuration must be a JSON object')
    return data


SPICE_INCLUDE = re.compile(
    r'''(?im)^\s*\.(?P<kind>include|inc|lib)\s+(?P<token>"(?P<double>[^"\r\n]+)"|'(?P<single>[^'\r\n]+)'|(?P<bare>[^\s;]+))(?P<tail>[^\r\n]*)''')
VERILOG_INCLUDE = re.compile(r'(?m)^\s*`include\s+"(?P<file>[^"\r\n]+)"')
READMEM = re.compile(r'\$readmem[hb]\s*\(\s*"(?P<file>[^"\r\n]+)"')
TCL_SOURCE = re.compile(r'(?m)^\s*source\s+(?P<token>"(?P<double>[^"\r\n]+)"|\{(?P<brace>[^}\r\n]+)\}|(?P<bare>[^\s;]+))')
FILE_KEYS = {'LAYOUT_FILE', 'MAGICRC', 'NETGEN_SETUP', 'LVS_SETUP'}
OUTPUT_ROOTS = {'WORK_ROOT', 'LOG_ROOT', 'SIGNOFF_ROOT'}


def absolute(path: Path) -> Path:
    # Keep lexical symlink paths: their containing directories determine includes.
    return Path(os.path.abspath(path))


def archive_path(path: Path, home: Path | None = None) -> str:
    path, home = absolute(path), absolute(home or Path.home())
    try:
        relative = path.relative_to(home)
        return ('files/' + relative.as_posix()).removesuffix('/.')
    except ValueError:
        return ('external/' + path.as_posix().lstrip('/')).rstrip('/')


class Packager:
    def __init__(self, environment):
        self.environment = environment
        self.home = absolute(Path(environment.get('HOME', str(Path.home()))))
        if self.home == Path(self.home.anchor):
            raise ConfigError('HOME must identify a home directory, not the filesystem root')
        self.external = {}
        self.roots = {}
        self.files = {}
        self.generated = {}
        self.originals = set()
        self.references = []

    def archive_path(self, path):
        return archive_path(path, self.home)

    def redact(self, value):
        """Remove the local HOME prefix from textual archive content/provenance."""
        if isinstance(value, str):
            return re.sub(re.escape(str(self.home)) + r"(?=/|$|[\s\"'])", '$HOME', value)
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, dict):
            return {key: self.redact(item) for key, item in value.items()}
        return value

    def expand(self, value, context, stack=()):
        if not isinstance(value, str):
            raise ConfigError(f'Expected a string path/setting, got {value!r}')
        def replace(match):
            name = match.group('braced') or match.group('plain')
            if name in stack:
                raise ConfigError('Cyclic variable reference: ' + ' -> '.join((*stack, name)))
            if name in context:
                setting = context[name]
            elif name in self.environment:
                setting = self.environment[name]
            else:
                raise ConfigError(f'Unresolved variable ${name} in {value!r}; supply --env {name}=VALUE')
            if isinstance(setting, (dict, list)):
                raise ConfigError(f'${name} refers to a non-scalar value')
            resolved = self.expand(str(setting), context, (*stack, name))
            if name not in context:
                self.external[name] = resolved
            return resolved
        return VARIABLE_RE.sub(replace, value)

    def paths(self, value, parent, context):
        expanded = self.expand(value, context)
        leading = VARIABLE_RE.match(value)
        if leading and value[leading.end():].startswith('/'):
            key = leading.group('braced') or leading.group('plain')
            root = Path(self.expand(leading.group(0), context))
            self.roots[key] = str(absolute(root if root.is_absolute() else parent / root))
        if expanded.startswith('~/'):
            expanded = str(self.environment.get('HOME', Path.home())) + expanded[1:]
            self.external['HOME'] = str(self.environment.get('HOME', Path.home()))
        path = Path(expanded)
        pattern = str(path if path.is_absolute() else parent / path)
        matches = sorted(glob.glob(pattern)) if glob.has_magic(pattern) else [pattern]
        if not matches:
            raise ConfigError(f'No files match {value!r} ({pattern})')
        result = []
        for match in matches:
            path = absolute(Path(match))
            if not path.is_file():
                raise ConfigError(f'Referenced file not found: {value!r} -> {path}')
            result.append(path)
        return result

    def add(self, path):
        path = absolute(path)
        self.files[self.archive_path(path)] = path
        return self.archive_path(path)

    def store(self, path, content):
        content = self.redact(content.decode('utf-8')).encode('utf-8')
        name = self.add(path)
        if name in self.generated and self.generated[name] != content:
            raise ConfigError(f'{path}: referenced with incompatible variable contexts')
        self.generated[name] = content
        if path.read_bytes() != content:
            self.originals.add(path)
        return name

    def config(self, path, context, stack=()):
        path = absolute(path)
        if path in stack:
            raise ConfigError('Cyclic INCLUDE_CONFIGS: ' + ' -> '.join(map(str, (*stack, path))))
        # Includes alter the active scalar environment in their JSON order.
        data = load_lvs_config(path)
        relocated = {}
        for key, value in data.items():
            if key == 'INCLUDE_CONFIGS' or key in FILE_KEYS or key.endswith(('_FILE', '_FILES')):
                values = value if isinstance(value, list) else [value]
                targets = []
                resolved_targets = []
                for item in values:
                    if not isinstance(item, str):
                        raise ConfigError(f'{path}: {key} must contain strings')
                    if not item.strip():
                        continue
                    for child in self.paths(item, path.parent, context):
                        self.references.append({'from': str(path), 'key': key, 'reference': item, 'file': str(child)})
                        if key == 'INCLUDE_CONFIGS':
                            name = self.config(child, context, (*stack, path))
                        else:
                            role = ('spice' if key.startswith('LVS_SPICE_FILES') else
                                    'verilog' if key.startswith('LVS_VERILOG_FILES') else None)
                            name = self.source(child, context, role=role)
                        targets.append('$LVS_ARCHIVE_ROOT/' + name)
                        resolved_targets.append(str(child))
                context[key] = resolved_targets if isinstance(value, list) else (resolved_targets[0] if resolved_targets else '')
                relocated[key] = targets if isinstance(value, list) else (targets[0] if len(targets) == 1 else targets if targets else '')
            elif isinstance(value, str):
                expanded = self.expand(value, context)
                context[key] = expanded
                if key in OUTPUT_ROOTS:
                    relocated[key] = '$LVS_ARCHIVE_ROOT/work/' + key.lower()
                elif key.endswith('_ROOT') or key == 'HOME':
                    root = absolute(Path(expanded) if Path(expanded).is_absolute() else path.parent / expanded)
                    self.roots[key] = str(root)
                    relocated[key] = '$LVS_ARCHIVE_ROOT/' + self.archive_path(root)
                else:
                    relocated[key] = value
            else:
                relocated[key] = value
                if not isinstance(value, list):
                    context[key] = value
        return self.store(path, (json.dumps(relocated, indent=2) + '\n').encode())

    def source(self, path, context, stack=(), role=None):
        path = absolute(path)
        if path in stack:
            raise ConfigError('Cyclic source include: ' + ' -> '.join(map(str, (*stack, path))))
        name = self.add(path)
        suffix = path.suffix.lower()
        if role is None:
            role = ('spice' if suffix in {'.sp', '.spice', '.spi', '.cir', '.cdl', '.lib', '.inc'} else
                    'verilog' if suffix in {'.v', '.sv', '.vh', '.svh'} else
                    'tcl' if suffix == '.tcl' else None)
        if role is None:
            return name
        # Compare repeated references too: a file cannot resolve differently in
        # two config contexts while occupying one location in the archive.
        text = path.read_text(encoding='utf-8')
        replacements = []
        patterns = ([SPICE_INCLUDE] if role == 'spice' else
                    [TCL_SOURCE] if role == 'tcl' else [VERILOG_INCLUDE, READMEM])
        scan = text
        if role == 'verilog':
            # Mask comments without changing offsets or quoted filename strings.
            def mask(match):
                value = match.group(0)
                return value if value.startswith('"') else ''.join('\n' if c == '\n' else ' ' for c in value)
            scan = re.sub(r'"(?:\\.|[^"\\])*"|/\*.*?\*/|//[^\n]*', mask, text, flags=re.S)
            for directive in re.finditer(r'(?m)^\s*`include\b', scan):
                if VERILOG_INCLUDE.match(scan, directive.start()) is None:
                    raise ConfigError(f'{path}: dynamic Verilog include cannot be packaged')
            for directive in re.finditer(r'\$readmem[hb]\s*\(', scan):
                if READMEM.match(scan, directive.start()) is None:
                    raise ConfigError(f'{path}: dynamic readmem filename cannot be packaged')
        for pattern in patterns:
            for match in pattern.finditer(scan):
                if pattern is SPICE_INCLUDE:
                    value = match.group('double') or match.group('single') or match.group('bare')
                    if (match.group('kind').lower() == 'lib' and match.group('bare')
                            and not re.split(r'[;$]', match.group('tail'), maxsplit=1)[0].strip() and not any(c in value for c in '/.$')):
                        continue  # .lib section declaration rather than external file.
                elif pattern is TCL_SOURCE:
                    value = match.group('double') or match.group('brace') or match.group('bare')
                    if '[' in value:
                        raise ConfigError(f'{path}: dynamic Tcl source cannot be packaged: {value}')
                else:
                    value = match.group('file')
                reference = value
                if pattern is TCL_SOURCE:
                    reference = re.sub(r'\$(?:::)?env\(([A-Za-z_][A-Za-z0-9_]*)\)',
                                       lambda match: '${' + match.group(1) + '}', reference)
                children = self.paths(reference, path.parent, context)
                if len(children) != 1:
                    raise ConfigError(f'{path}: include must identify exactly one file: {value}')
                child = children[0]
                child_name = self.source(child, context, (*stack, path),
                                         role=None if pattern is READMEM else role)
                relative = os.path.relpath(child_name, str(Path(name).parent)).replace(os.sep, '/')
                if any(c in relative for c in '"\\\n\r'):
                    raise ConfigError(f'Unsupported character in include path: {relative}')
                group = 'token' if pattern in (SPICE_INCLUDE, TCL_SOURCE) else 'file'
                replacement = '"' + relative + '"' if group == 'token' else relative
                if pattern is TCL_SOURCE:
                    if any(c in relative for c in '{}'):
                        raise ConfigError(f'Unsupported Tcl include filename: {relative}')
                    replacement = '[file join [file dirname [info script]] {' + relative + '}]'
                replacements.append((*match.span(group), replacement))
                self.references.append({'from': str(path), 'reference': value, 'file': str(child)})
        for start, end, replacement in sorted(replacements, reverse=True):
            text = text[:start] + replacement + text[end:]
        return self.store(path, text.encode())

    def setup(self):
        lines = ['#!/usr/bin/env bash', '# Source this file from Bash after extracting the archive.',
                 'export LVS_ARCHIVE_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"',
                 'export LVS_ARCHIVE_CONFIG="$LVS_ARCHIVE_ROOT/lvs_config.json"']
        for key, value in sorted({**self.external, **self.roots}.items()):
            if key in ('LVS_ARCHIVE_ROOT', 'LVS_ARCHIVE_CONFIG'):
                continue
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
                raise ConfigError(f'Invalid environment variable name: {key!r}')
            # Only referenced environment settings are exported, never the whole environment.
            if str(value).startswith('/'):
                tail = self.archive_path(Path(value))
                lines.append(f'export {key}="$LVS_ARCHIVE_ROOT"/{shlex.quote(tail)}')
            else:
                lines.append(f'export {key}={shlex.quote(str(value))}')
        for key in sorted(OUTPUT_ROOTS):
            lines.append(f'export {key}="$LVS_ARCHIVE_ROOT/work/{key.lower()}"')
        lines.append('mkdir -p -- "$WORK_ROOT" "$LOG_ROOT" "$SIGNOFF_ROOT"')
        return self.redact('\n'.join(lines) + '\n').encode()


def package(config, output, environment):
    config, output = absolute(config), absolute(output)
    packager = Packager(environment)
    entry = packager.config(config, {})
    if output in packager.files.values():
        raise ConfigError('Archive output must not overwrite a referenced input file')
    manifest = {'path_base': 'HOME', 'originals_home_redacted': True, 'config': 'lvs_config.json', 'original_config': packager.archive_path(config),
                'files': [], 'roots': {key: packager.archive_path(Path(value))
                                      for key, value in packager.roots.items()},
                'references': packager.redact(packager.references)}
    for name, source in sorted(packager.files.items()):
        checksum = hashlib.sha256()
        with source.open('rb') as stream:
            while chunk := stream.read(1024 * 1024):
                checksum.update(chunk)
        manifest['files'].append({'source': packager.archive_path(source), 'archive': name, 'original_sha256': checksum.hexdigest(),
                                  'relocated': name in packager.generated})
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
        mode = 'w:gz' if output.name.endswith(('.gz', '.tgz')) else 'w'
        with tarfile.open(temporary, mode, dereference=True) as archive:
            def add_bytes(name, content, mode=0o644):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(content), mode
                archive.addfile(info, io.BytesIO(content))
            for name, source in sorted(packager.files.items()):
                if name in packager.generated:
                    add_bytes(name, packager.generated[name])
                else:
                    archive.add(source, arcname=name, recursive=False)
            for source in sorted(packager.originals):
                add_bytes('originals/' + packager.archive_path(source),
                          packager.redact(source.read_text(encoding='utf-8')).encode('utf-8'))
            add_bytes('lvs_config.json', packager.generated[entry])
            add_bytes('setup_env.sh', packager.setup(), 0o755)
            add_bytes('manifest.json', (json.dumps(manifest, indent=2) + '\n').encode())
            add_bytes('README.txt', b'Source ./setup_env.sh from Bash, then use "$LVS_ARCHIVE_CONFIG".\n'
                      b'files/ paths are HOME-relative; external/ holds dependencies outside HOME.\n'
                      b'originals/ holds reference copies with the original HOME prefix removed.\n'
                      b'Only referenced files are included, not a complete PDK or LVS tool installation.\n')
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return len(packager.files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('-o', '--output', required=True, type=Path)
    parser.add_argument('--env', action='append', default=[], metavar='NAME=VALUE', help='override a referenced environment variable')
    parser.add_argument('--manifest', type=Path, help='integration LVS manifest supplying its environment')
    args = parser.parse_args(argv)
    try:
        environment = dict(os.environ)
        if args.manifest:
            environment.update(json.loads(args.manifest.read_text())['environment'])
        for setting in args.env:
            key, separator, value = setting.partition('=')
            if not separator or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
                raise ConfigError(f'Expected --env NAME=VALUE, got {setting!r}')
            environment[key] = value
        count = package(args.config, args.output, environment)
        print(f'Archived {count} referenced files: {args.output}')
        return 0
    except (IntegrationError, OSError, ValueError, KeyError, TypeError, UnicodeError, tarfile.TarError) as exc:
        import sys
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
