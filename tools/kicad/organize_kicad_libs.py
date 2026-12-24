"""Import vendor LIB_*.zip assets into the project's shared HPC libraries.

ZIPs remain untouched. All output is planned and checked before writing; differing
unprocessed footprint/model assets require --overwrite. Processed parts are skipped. --dry-run performs the same checks without writes.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LIBRARIES = PROJECT_ROOT / 'hardware/electronics/libraries'
MODEL_PREFIX = '${HPC_LIBRARY}/3dmodels'
REMOVE_FIELDS = {'Mouser Price/Stock', 'Manufacturer_Name', 'Height'}
PART_FIELDS = {'Mouser Part Number', 'Manufacturer_Part_Number'}
GRAPHICS = {'rectangle', 'polyline', 'circle', 'arc', 'text', 'bezier', 'pin'}
TOKEN = re.compile(r'\s+|;[^\n]*|"(?:\\.|[^"\\])*"|[()]|[^\s()";]+')


def quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def value(atom: str) -> str:
    return json.loads(atom) if atom.startswith('"') else atom


def parse(text: str) -> list:
    """Read balanced KiCad S-expressions, including quoted parentheses and escapes."""
    stack, roots = [], []
    position = 0
    for match in TOKEN.finditer(text.lstrip('\ufeff')):
        if match.start() != position:
            raise ValueError('Invalid S-expression token')
        position = match.end()
        token = match.group()
        if token.isspace() or token.startswith(';'):
            continue
        if token == '(':
            node = []
            (stack[-1] if stack else roots).append(node)
            stack.append(node)
        elif token == ')':
            if not stack:
                raise ValueError('Unbalanced closing parenthesis')
            stack.pop()
        else:
            if not stack:
                raise ValueError('Atom outside S-expression')
            stack[-1].append(token)
    if stack or len(roots) != 1 or position != len(text.lstrip('\ufeff')):
        raise ValueError('Expected one balanced S-expression')
    return roots[0]


def dump(node: list, level: int = 0) -> str:
    head = []
    children = []
    for item in node:
        if isinstance(item, list):
            children.append(dump(item, level + 1))
        elif children:
            children.append('  ' * (level + 1) + item)
        else:
            head.append(item)
    if not children:
        return '  ' * level + '(' + ' '.join(head) + ')'
    return ('  ' * level + '(' + ' '.join(head) + '\n' + '\n'.join(children)
            + '\n' + '  ' * level + ')')


def children(node: list, tag: str) -> list[list]:
    return [x for x in node if isinstance(x, list) and x and x[0] == tag]


def walk(node: list):
    yield node
    for item in node:
        if isinstance(item, list):
            yield from walk(item)


def property_node(name: str, text: str, y: float = 0, hidden: bool = True) -> list:
    return parse(f'(property {quoted(name)} {quoted(text)} (at 0 {y} 0) '
                 f'(effects (font (size 1.27 1.27)) {"hide" if hidden else ""}))')


def normalize_symbol(symbol: list, footprints: set[str], library: str) -> None:
    for node in list(walk(symbol)):
        props = children(node, 'property')
        lookup = {value(p[1]): p for p in props}
        part = next((lookup[n] for n in ('Mouser Part Number', 'Manufacturer_Part_Number')
                     if n in lookup and value(lookup[n][2]).strip()), None)
        if any(n in lookup for n in PART_FIELDS):
            merged = copy.deepcopy(part or lookup[next(n for n in PART_FIELDS if n in lookup)])
            merged[1] = quoted('MPN')
            node[:] = [x for x in node if x not in props or value(x[1]) not in PART_FIELDS | {'MPN'}]
            node.append(merged)
        node[:] = [x for x in node if not (isinstance(x, list) and x and x[0] == 'property'
                                           and value(x[1]) in REMOVE_FIELDS)]
        for prop in children(node, 'property'):
            name = value(prop[1])
            if name.lower() in {'reference', 'designator'}:
                prop[2] = quoted(re.sub('IC', 'U', value(prop[2]), flags=re.IGNORECASE))
            if name == 'Footprint' and value(prop[2]):
                footprint = value(prop[2]).replace('\\', '/').split('/')[-1].split(':')[-1]
                footprint = footprint.removesuffix('.kicad_mod')
                if footprint not in footprints:
                    raise ValueError(f'{value(symbol[1])}: footprint {footprint!r} is missing')
                prop[2] = quoted(f'{library}:{footprint}')
    # These SamacSys files place pins/graphics directly in the parent symbol.
    # Move them into the standard unit container without changing their geometry.
    flat = [x for x in symbol if isinstance(x, list) and x and x[0] in GRAPHICS]
    if flat:
        symbol[:] = [x for x in symbol if x not in flat]
        symbol.append(['symbol', quoted(value(symbol[1]) + '_1_1'), *flat])


def model_node(path: str) -> list:
    return parse(f'(model {quoted(path)} (offset (xyz 0 0 0)) '
                 '(scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))')


def merge_symbol_fields(existing: list, incoming: list) -> list:
    """Update property values without replacing symbol geometry or field placement."""
    merged = copy.deepcopy(existing)
    merged[:] = [x for x in merged if not (isinstance(x, list) and x and x[0] == 'property'
                                          and value(x[1]) in REMOVE_FIELDS | PART_FIELDS)]
    lookup = {value(p[1]): p for p in children(merged, 'property')}
    for prop in children(incoming, 'property'):
        name = value(prop[1])
        if name == 'ki_description' and 'Description' in lookup:
            name = 'Description'
        if name in lookup:
            lookup[name][2] = prop[2]
        else:
            merged.append(copy.deepcopy(prop))
    for prop in children(merged, 'property'):
        if value(prop[1]).lower() in {'reference', 'designator'}:
            prop[2] = quoted(re.sub('IC', 'U', value(prop[2]), flags=re.IGNORECASE))
    return merged


def normalize_footprint(footprint: list, models: dict[str, str], prefix: str) -> None:
    for node in walk(footprint):
        if node[0] == 'fp_text' and node[1].lower() == 'reference':
            node[2] = quoted(re.sub('IC', 'U', value(node[2]), flags=re.IGNORECASE))
        if node[0] == 'property' and value(node[1]).lower() in {'reference', 'designator'}:
            node[2] = quoted(re.sub('IC', 'U', value(node[2]), flags=re.IGNORECASE))
        if node[0] == 'model':
            basename = value(node[1]).replace('\\', '/').split('/')[-1]
            if basename.casefold() not in models:
                raise ValueError(f'Missing model {basename!r} in package')
            node[1] = quoted(prefix.rstrip('/') + '/' + models[basename.casefold()])
    if not children(footprint, 'model') and models:
        if len(models) != 1:
            raise ValueError('Cannot infer model for footprint with multiple models')
        footprint.append(model_node(prefix.rstrip('/') + '/' + next(iter(models.values()))))


def scaffold(part: str, library: str) -> tuple[list, list]:
    warning = 'INCOMPLETE SCAFFOLD: 3D-only source; no pins or pads; NOT FOR FABRICATION'
    symbol = ['symbol', quoted(part), ['in_bom', 'no'], ['on_board', 'no'],
              property_node('Reference', 'U', 5.08, False),
              property_node('Value', part, 2.54, False),
              property_node('Footprint', f'{library}:{part}'),
              property_node('Datasheet', ''), property_node('MPN', ''),
              property_node('ki_description', warning),
              property_node('Import_Status', 'INCOMPLETE_3D_ONLY'),
              ['symbol', quoted(part + '_1_1')]]
    footprint = parse(f'(module {quoted(part)} (layer F.Cu) (descr {quoted(warning)}) '
                      '(attr virtual) '
                      '(fp_text reference "U" (at 0 5.08) (layer F.SilkS) '
                      '(effects (font (size 1.27 1.27) (thickness 0.15)))) '
                      f'(fp_text value {quoted(part)} (at 0 2.54) (layer F.Fab) '
                      '(effects (font (size 1.27 1.27) (thickness 0.15)))) '
                      '(fp_text user "INCOMPLETE: NO PADS" (at 0 0) (layer F.Fab) '
                      '(effects (font (size 1.27 1.27) (thickness 0.15)))))')
    return symbol, footprint


def plan_import(source: Path, symbol_path: Path, pretty: Path, models_dir: Path,
                library: str, prefix: str, overwrite: bool = False,
                report_path: Path | None = None) -> tuple[dict[Path, bytes], dict]:
    """Plan the entire batch before modifying any library or source archive."""
    outputs: dict[Path, bytes] = {}
    existing_lib = parse(symbol_path.read_text(encoding='utf-8')) if symbol_path.exists() else parse(
        '(kicad_symbol_lib (version 20211014) (generator organize_kicad_libs))')
    if existing_lib[0] != 'kicad_symbol_lib':
        raise ValueError(f'Not a symbol library: {symbol_path}')
    symbols = {value(s[1]): s for s in children(existing_lib, 'symbol')}
    original_lib = copy.deepcopy(existing_lib)
    sibling_libraries = {}
    for path in sorted(symbol_path.parent.glob('*.kicad_sym')):
        if path.resolve() != symbol_path.resolve():
            lib = parse(path.read_text(encoding='utf-8-sig'))
            if lib[0] != 'kicad_symbol_lib':
                raise ValueError(f'Not a symbol library: {path}')
            sibling_libraries[path] = lib
    history_path = report_path or source / 'import-report.json'
    history = json.loads(history_path.read_text(encoding='utf-8-sig')) if history_path.exists() else {}
    # Legacy reports describe the default destination. New reports bind history
    # to the destination, so an unrelated library never inherits its import status.
    history_destination = history.get('symbol_library', str(LIBRARIES / 'symbols/HPC.kicad_sym'))
    processed, fields_only = set(), set()
    history_matches = history.get('library') == library and Path(history_destination).resolve() == symbol_path.resolve()
    if history_matches:
        for entry in history.get('archives', []):
            processed.update(entry.get('symbols', []))
            fields_only.update(entry.get('fields_only_symbols', []))
    seen_symbols = {}
    report = {'schema_version': 1, 'library': library, 'model_prefix': prefix,
              'symbol_library': str(symbol_path.resolve()), 'archives': [],
              'processed_symbols': sorted(processed), 'additional_field_updates': []}
    processed.update(history.get('processed_symbols', []) if history.get('symbol_library') == str(symbol_path.resolve()) else [])
    fields_only.update(history.get('fields_only_symbols', []) if history.get('symbol_library') == str(symbol_path.resolve()) else [])
    previous_archives = {entry['archive']: entry for entry in history.get('archives', [])} if history_matches else {}
    additional_processed = {(entry['library'], entry['symbol']) for entry in
                            history.get('additional_field_updates', [])} if history_matches else set()
    report['additional_field_updates'] = copy.deepcopy(history.get('additional_field_updates', [])) if history_matches else []
    retained_assets: set[Path] = set()
    for entry in previous_archives.values():
        retained_assets.update(pretty / (name + '.kicad_mod') for name in entry.get('footprints', []))
        retained_assets.update(models_dir / name for name in entry.get('models', []))

    def add(path: Path, content: bytes):
        if path in retained_assets and path.exists():
            outputs[path] = path.read_bytes()
            return
        if path in outputs and outputs[path] != content:
            raise ValueError(f'Conflicting assets in input archives: {path.name}')
        if path.exists() and path.read_bytes() != content and not overwrite:
            raise ValueError(f'Refusing to overwrite differing asset: {path}. Use --overwrite after review.')
        outputs[path] = content

    for archive_path in sorted(source.glob('LIB_*.zip')):
        previous = previous_archives.get(archive_path.name)
        if previous and all(name in processed and name in symbols for name in previous.get('symbols', [])):
            paths = [pretty / (name + '.kicad_mod') for name in previous.get('footprints', [])]
            paths += [models_dir / name for name in previous.get('models', [])]
            if previous.get('symbols') and all(path.is_file() for path in paths):
                entry = copy.deepcopy(previous)
                entry['skipped'] = True
                report['archives'].append(entry)
                for path in paths:
                    outputs[path] = path.read_bytes()
                continue
        with ZipFile(archive_path) as archive:
            assets = {}
            for info in archive.infolist():
                path = PurePosixPath(info.filename.replace('\\', '/'))
                if path.is_absolute() or '..' in path.parts or any(':' in p for p in path.parts):
                    raise ValueError(f'Unsafe ZIP member: {info.filename}')
                if info.is_dir():
                    continue
                folders = {p.casefold() for p in path.parts[:-1]}
                if ('kicad' in folders and path.suffix.lower() in {'.kicad_sym', '.kicad_mod'}
                        or '3d' in folders and path.suffix.lower() in {'.stp', '.step', '.wrl'}):
                    assets[info.filename] = archive.read(info)
            model_assets = {n: b for n, b in assets.items() if PurePosixPath(n).suffix.lower() in {'.stp', '.step', '.wrl'}}
            model_names = {}
            for n, b in model_assets.items():
                name = PurePosixPath(n.replace('\\', '/')).name
                if name.casefold() in model_names and model_names[name.casefold()] != name:
                    raise ValueError(f'Case-insensitive model collision: {name}')
                model_names[name.casefold()] = name
                add(models_dir / name, b)
            mods = {}
            imported = []
            for n, b in assets.items():
                suffix = PurePosixPath(n).suffix.lower()
                if suffix == '.kicad_mod':
                    mod = parse(b.decode('utf-8-sig'))
                    if mod[0] not in {'module', 'footprint'}:
                        raise ValueError(f'Not a footprint: {n}')
                    name = value(mod[1])
                    if name != PurePosixPath(n).stem:
                        raise ValueError(f'Footprint name differs from filename: {n}')
                    if name in mods:
                        raise ValueError(f'Duplicate footprint in package: {name}')
                    mods[name] = mod
                elif suffix == '.kicad_sym':
                    lib = parse(b.decode('utf-8-sig'))
                    if lib[0] != 'kicad_symbol_lib':
                        raise ValueError(f'Not a symbol library: {n}')
                    imported.extend(children(lib, 'symbol'))
            only_3d = bool(model_names) and not mods and not imported
            warnings = []
            if only_3d:
                part = archive_path.stem.removeprefix('LIB_')
                symbol, mod = scaffold(part, library)
                for model in model_names.values():
                    mod.append(model_node(prefix.rstrip('/') + '/' + model))
                imported.append(symbol)
                mods[part] = mod
                warnings.append('3D-ONLY ARCHIVE: created EMPTY symbol (NO PINS) and footprint (NO PADS). '
                                'NOT FOR FABRICATION. Model alignment is unverified.')
            elif not imported or not mods:
                raise ValueError(f'{archive_path.name}: incomplete package; expected both symbols and footprints')
            for name, mod in mods.items():
                normalize_footprint(mod, model_names, prefix)
                add(pretty / (name + '.kicad_mod'), (dump(mod) + '\n').encode())
            for symbol in imported:
                name = value(symbol[1])
                if name in processed and name in symbols:
                    continue
                normalize_symbol(symbol, set(mods), library)
                name = value(symbol[1])
                if name in seen_symbols and seen_symbols[name] != symbol:
                    raise ValueError(f'Conflicting input symbols: {name}')
                seen_symbols[name] = copy.deepcopy(symbol)
                for path, lib in sibling_libraries.items():
                    if (str(path.resolve()), name) in additional_processed:
                        continue
                    for existing in children(lib, 'symbol'):
                        if value(existing[1]) == name:
                            lib[lib.index(existing)] = merge_symbol_fields(existing, symbol)
                            report['additional_field_updates'].append({'library': str(path.resolve()), 'symbol': name})
                            additional_processed.add((str(path.resolve()), name))
                if name in symbols:
                    symbol = merge_symbol_fields(symbols[name], symbol)
                    fields_only.add(name)
                    existing_lib[existing_lib.index(symbols[name])] = symbol
                else:
                    existing_lib.append(symbol)
                symbols[name] = symbol
                processed.add(name)
            report['archives'].append({'archive': archive_path.name, 'status': 'incomplete_3d_only' if only_3d else 'imported_unverified',
                                       'symbols': [value(s[1]) for s in imported], 'footprints': sorted(mods),
                                       'models': sorted(model_names.values()), 'warnings': warnings})
            report['archives'][-1]['fields_only_symbols'] = sorted(
                value(s[1]) for s in imported if value(s[1]) in fields_only)
    report['processed_symbols'] = sorted(processed)
    report['fields_only_symbols'] = sorted(fields_only)
    if report['archives']:
        outputs[symbol_path] = (symbol_path.read_bytes() if existing_lib == original_lib and symbol_path.exists()
                                else (dump(existing_lib) + '\n').encode())
        for path, lib in sibling_libraries.items():
            if any(update['library'] == str(path.resolve()) for update in report['additional_field_updates']):
                outputs[path] = (path.read_bytes() if lib == parse(path.read_text(encoding='utf-8-sig'))
                                 else (dump(lib) + '\n').encode())
    return outputs, report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, default=LIBRARIES)
    parser.add_argument('--dest-symbol-lib', type=Path, default=LIBRARIES / 'symbols/HPC.kicad_sym')
    parser.add_argument('--dest-pretty-dir', type=Path, default=LIBRARIES / 'footprints/HPC.pretty')
    parser.add_argument('--dest-model-dir', type=Path, default=LIBRARIES / '3dmodels')
    parser.add_argument('--library-name', default='HPC', help='KiCad footprint library nickname')
    parser.add_argument('--model-prefix', default=MODEL_PREFIX, help='KiCad model path prefix (default: ${HPC_LIBRARY}/3dmodels)')
    parser.add_argument('--report', type=Path, help='Defaults to SOURCE_DIR/import-report.json')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--overwrite', action='store_true', help='Replace differing unprocessed footprint/model assets; processed parts are always skipped')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.source_dir.is_dir():
        raise ValueError(f'Source directory not found: {args.source_dir}')
    if args.dest_pretty_dir.suffix != '.pretty' or args.dest_symbol_lib.suffix != '.kicad_sym':
        raise ValueError('Destinations must be a .pretty folder and a .kicad_sym file')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', args.library_name):
        raise ValueError('Invalid KiCad library nickname')
    report_path = (args.report or args.source_dir / 'import-report.json').resolve()
    outputs, report = plan_import(args.source_dir.resolve(), args.dest_symbol_lib.resolve(),
                                  args.dest_pretty_dir.resolve(), args.dest_model_dir.resolve(),
                                  args.library_name, args.model_prefix, args.overwrite, report_path)
    if not report['archives']:
        print(f'No LIB_*.zip archives found in {args.source_dir}')
        return 0
    for entry in report['archives']:
        print(f"{entry['archive']}: {len(entry['symbols'])} symbol(s), {len(entry['footprints'])} footprint(s), {len(entry['models'])} model(s)")
        if entry.get('skipped'):
            print('  Already processed: skipped; existing KiCad files retained.')
        for warning in entry['warnings']:
            print('  WARNING: ' + warning)
        for name in entry['fields_only_symbols'] if not entry.get('skipped') else []:
            print(f'  Fields updated; existing graphics/pins preserved: {name}')
    for update in report['additional_field_updates']:
        path = Path(update['library'])
        if path in outputs and outputs[path] != path.read_bytes():
            print(f"Fields updated in {path.name}; graphics/pins preserved: {update['symbol']}")
    if report_path.suffix.lower() != '.json':
        raise ValueError('Report destination must be a .json file')
    if report_path in outputs or report_path == args.dest_symbol_lib.resolve():
        raise ValueError('Report path overlaps an asset destination')
    outputs[report_path] = (json.dumps(report, indent=2, ensure_ascii=False) + '\n').encode()
    if args.dry_run:
        print(f'Dry run: {len(outputs)} output files planned; no files written.')
        return 0
    for path, data in outputs.items():
        if path.exists() and path.read_bytes() == data:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.import-tmp')
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    print(f'Imported {len(report["archives"])} archives. Sources retained. Report: {report_path}')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        raise SystemExit(1)
