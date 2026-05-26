#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ckt.py - File integrity manifest tool

A single-file utility for generating and verifying file integrity manifests.
Designed for software delivery verification where Git or other version
control is not available on the deployment target.

Requirements: Python 3.6+, standard library only.

Usage:
    python ckt.py init                  Create default config file
    python ckt.py generate              Create manifest from current state
    python ckt.py verify                Verify current state against manifest
    python ckt.py diff old.txt new.txt  Compare two manifest files

License: BSD 3-Clause
"""

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

__version__ = "1.0.0"
__author__ = "monou.jp"
__license__ = "BSD-3-Clause"


# ---------------------------------------------------------------------------
# Default configuration
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = """# manifest.ini configuration file
#
# Pattern syntax (subset of .gitignore):
#   *.ext           files with extension
#   name/           directory named 'name' (anywhere)
#   path/to/file    specific relative path from root
#   **/pattern      recursive match
#   prefix*         prefix match
#
# Lines starting with # are comments. Blank lines are ignored.

[settings]
algorithm = sha256
manifest_file = MANIFEST.sha256

[exclude]
# --- Version control ---
.git/
.svn/
.hg/

# --- Python ---
__pycache__/
*.pyc
*.pyo
.venv/
venv/
env/
.pytest_cache/
.mypy_cache/

# --- Node / JS ---
node_modules/

# --- Editor / IDE / OS ---
.vscode/
.idea/
*.swp
*.swo
*~
.DS_Store
Thumbs.db

# --- Runtime data (uploads, DB, logs, cache) ---
uploads/
upload/
storage/
tmp/
temp/
cache/
logs/
log/
*.log
*.sqlite
*.sqlite3
*.db
*.db-journal
*.pid

# --- Build artifacts ---
build/
dist/
*.egg-info/

# --- Manifest itself ---
MANIFEST.sha256
MANIFEST.sha256.json

[include]
# Optional: when non-empty, only files matching these patterns are tracked.
# Leave empty to track everything not in [exclude].
"""


# ---------------------------------------------------------------------------
# Terminal color support
# ---------------------------------------------------------------------------

class Color:
    RESET = '\033[0m'
    RED = '\033[31m'
    GREEN = '\033[32m'
    YELLOW = '\033[33m'
    BLUE = '\033[34m'
    CYAN = '\033[36m'
    GRAY = '\033[90m'
    BOLD = '\033[1m'

    @classmethod
    def disable(cls):
        for attr in ('RESET', 'RED', 'GREEN', 'YELLOW',
                     'BLUE', 'CYAN', 'GRAY', 'BOLD'):
            setattr(cls, attr, '')


def supports_color():
    """Detect terminal color support."""
    if os.environ.get('NO_COLOR'):
        return False
    if not hasattr(sys.stdout, 'isatty') or not sys.stdout.isatty():
        return False
    if sys.platform == 'win32':
        # Try to enable ANSI escape sequences on modern Windows
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            # ENABLE_PROCESSED_OUTPUT = 0x0001
            # ENABLE_WRAP_AT_EOL_OUTPUT = 0x0002
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
                return True
            return False
        except Exception:
            return False
    return True


# ---------------------------------------------------------------------------
# Config file parser (simple INI subset)
# ---------------------------------------------------------------------------

def parse_config(path):
    """Parse INI-like config with [settings], [exclude], [include] sections."""
    config = {
        'settings': {
            'algorithm': 'sha256',
            'manifest_file': 'MANIFEST.sha256',
        },
        'exclude': [],
        'include': [],
    }
    p = Path(path)
    if not p.exists():
        return config

    current = None
    try:
        with p.open('r', encoding='utf-8') as f:
            for raw in f:
                line = raw.rstrip('\r\n')
                stripped = line.strip()
                if not stripped or stripped.startswith('#'):
                    continue
                if stripped.startswith('[') and stripped.endswith(']'):
                    current = stripped[1:-1].strip().lower()
                    continue
                if current == 'settings':
                    if '=' in stripped:
                        key, _, value = stripped.partition('=')
                        config['settings'][key.strip()] = value.strip()
                elif current in ('exclude', 'include'):
                    config[current].append(stripped)
    except (OSError, UnicodeDecodeError) as e:
        raise RuntimeError("Cannot read config file {}: {}".format(path, e))
    return config


# ---------------------------------------------------------------------------
# Gitignore-style pattern matcher
# ---------------------------------------------------------------------------

def _pattern_to_regex(pattern):
    """Convert a .gitignore-style pattern to a compiled regex."""
    p = pattern.replace('\\', '/').strip()
    if not p:
        return None

    # Trailing slash = directory only
    is_dir_only = p.endswith('/')
    if is_dir_only:
        p = p[:-1]

    # Leading slash = anchored to root (we strip it; anchoring decided below)
    if p.startswith('/'):
        p = p[1:]
        anchored = True
    else:
        # A pattern containing '/' (other than trailing) is path-relative;
        # one without '/' matches at any depth.
        anchored = '/' in p

    out = []
    i = 0
    while i < len(p):
        c = p[i]
        if c == '*':
            if i + 1 < len(p) and p[i + 1] == '*':
                # ** = any depth
                if i + 2 < len(p) and p[i + 2] == '/':
                    out.append('(?:.*/)?')
                    i += 3
                else:
                    out.append('.*')
                    i += 2
            else:
                out.append('[^/]*')
                i += 1
        elif c == '?':
            out.append('[^/]')
            i += 1
        elif c in '.+(){}^$|\\':
            out.append('\\' + c)
            i += 1
        elif c == '[':
            # Bracket expression: copy through closing ]
            j = i + 1
            if j < len(p) and p[j] == '!':
                p2 = p[:j] + '^' + p[j + 1:]
                p = p2
            while j < len(p) and p[j] != ']':
                j += 1
            out.append(p[i:j + 1] if j < len(p) else '\\[')
            i = j + 1
        else:
            out.append(c)
            i += 1

    body = ''.join(out)
    prefix = '^' if anchored else '(?:^|.*/)'
    suffix = '/' if is_dir_only else '(?:$|/)'
    try:
        return re.compile(prefix + body + suffix)
    except re.error:
        return None


class PatternMatcher:
    """Match relative POSIX-style paths against a list of patterns."""

    def __init__(self, patterns):
        self._regexes = []
        for pat in patterns:
            rx = _pattern_to_regex(pat)
            if rx is not None:
                self._regexes.append(rx)

    def __bool__(self):
        return bool(self._regexes)

    def matches(self, rel_path, is_dir=False):
        if not self._regexes:
            return False
        p = rel_path.replace('\\', '/')
        # For directory tests, ensure trailing slash so dir-only patterns match
        candidates = [p]
        if is_dir:
            candidates.append(p + '/')
        for rx in self._regexes:
            for c in candidates:
                if rx.search(c):
                    return True
        return False


# ---------------------------------------------------------------------------
# File system traversal and hashing
# ---------------------------------------------------------------------------

def compute_hash(filepath, algorithm='sha256', block_size=65536):
    """Compute hash digest of a file."""
    h = hashlib.new(algorithm)
    with open(filepath, 'rb') as f:
        while True:
            chunk = f.read(block_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def walk_files(root, excluder, includer):
    """Yield (rel_posix_path, full_path, is_dir) for items under root.

    Directories matching excluder are pruned (not descended into).
    If includer has patterns, only items matching it are yielded.
    """
    root = Path(root).resolve()
    root_str = str(root)

    for dirpath, dirnames, filenames in os.walk(root_str, followlinks=False):
        rel_dir = os.path.relpath(dirpath, root_str).replace('\\', '/')
        if rel_dir == '.':
            rel_dir = ''

        # Prune directories in place
        kept = []
        for d in dirnames:
            rel_d = (rel_dir + '/' + d) if rel_dir else d
            if excluder.matches(rel_d, is_dir=True):
                continue
            kept.append(d)
        dirnames[:] = sorted(kept)

        # Handle empty or purely excluded directories as items themselves
        if rel_dir:
            # Check if this directory should be included
            is_included = not includer or includer.matches(rel_dir, is_dir=True)
            # If it's a leaf or we want to track directory structure
            if is_included:
                # We yield directories with a trailing slash in the rel_path to distinguish
                yield rel_dir + '/', dirpath, True

        for fname in sorted(filenames):
            rel = (rel_dir + '/' + fname) if rel_dir else fname
            if excluder.matches(rel, is_dir=False):
                continue
            if includer and not includer.matches(rel, is_dir=False):
                continue
            full = os.path.join(dirpath, fname)
            yield rel, full, False


# ---------------------------------------------------------------------------
# Manifest format I/O
# ---------------------------------------------------------------------------
#
# Manifest format:
#   # comment lines with metadata at top
#   <hex_hash>  <size_bytes>  <relative/posix/path>
#
# Two spaces are used as separators (sha256sum convention extended with size).
# ---------------------------------------------------------------------------

def write_manifest(path, entries, algorithm, root):
    """Write manifest file. entries: iterable of (rel, hash, size)."""
    ts = datetime.now(timezone.utc).isoformat(timespec='seconds')
    entries = list(entries)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write("# ckt.py v{}\n".format(__version__))
        f.write("# algorithm: {}\n".format(algorithm))
        f.write("# generated: {}\n".format(ts))
        f.write("# root: {}\n".format(Path(root).resolve().as_posix()))
        f.write("# files: {}\n".format(len(entries)))
        f.write("#\n")
        f.write("# Format: <hash>  <size>  <relative_path>\n")
        f.write("#\n")
        for rel, h, size in entries:
            f.write("{}  {}  {}\n".format(h, size, rel))


def read_manifest(path):
    """Read manifest file. Returns (entries_dict, metadata_dict).

    entries_dict: {rel_path: (hash, size)}
    metadata_dict: parsed from # key: value comments
    """
    entries = {}
    meta = {}
    meta_re = re.compile(r'^#\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+?)\s*$')
    with open(path, 'r', encoding='utf-8') as f:
        for raw in f:
            line = raw.rstrip('\r\n')
            if not line:
                continue
            if line.startswith('#'):
                m = meta_re.match(line)
                if m:
                    meta[m.group(1).lower()] = m.group(2)
                continue
            # Parse data line: hash<2sp>size<2sp>path  OR  hash<2sp>path
            idx1 = line.find('  ')
            if idx1 < 0:
                continue
            hash_val = line[:idx1]
            rest = line[idx1 + 2:]
            idx2 = rest.find('  ')
            if idx2 < 0:
                # sha256sum-style fallback
                entries[rest] = (hash_val, -1)
                continue
            size_str = rest[:idx2]
            path_str = rest[idx2 + 2:]
            try:
                size = int(size_str)
                entries[path_str] = (hash_val, size)
            except ValueError:
                # If middle field is not a number, treat as path with spaces
                entries[rest] = (hash_val, -1)
    return entries, meta


# ---------------------------------------------------------------------------
# Core operations
# ---------------------------------------------------------------------------

def operation_generate(root, config, output_path, quiet=False):
    """Generate manifest from current state of root directory."""
    excluder = PatternMatcher(config['exclude'])
    includer = PatternMatcher(config['include'])
    algorithm = config['settings'].get('algorithm', 'sha256')

    if algorithm not in hashlib.algorithms_available:
        raise RuntimeError("Algorithm not available: {}".format(algorithm))

    entries = []
    count = 0
    errors = []
    for rel, full, is_dir in walk_files(root, excluder, includer):
        try:
            if is_dir:
                # For directories, we don't compute hash, just record existence
                entries.append((rel, "directory", 0))
            else:
                h = compute_hash(full, algorithm)
                size = os.path.getsize(full)
                entries.append((rel, h, size))
            
            count += 1
            if not quiet and count % 25 == 0:
                sys.stderr.write("\r  Hashing... {} items".format(count))
                sys.stderr.flush()
        except (OSError, IOError) as e:
            errors.append((rel, str(e)))

    if not quiet:
        sys.stderr.write("\r{}\r".format(" " * 40))
        sys.stderr.flush()

    entries.sort(key=lambda x: x[0])
    write_manifest(output_path, entries, algorithm, root)

    for rel, err in errors:
        sys.stderr.write("  warning: cannot read {}: {}\n".format(rel, err))

    return count, len(errors)


def operation_verify(root, config, manifest_path, json_output=False, stats=False, verbose=False):
    """Verify current state against a stored manifest."""
    old_entries, meta = read_manifest(manifest_path)
    algorithm = meta.get('algorithm') or config['settings'].get('algorithm', 'sha256')

    excluder = PatternMatcher(config['exclude'])
    includer = PatternMatcher(config['include'])

    current = {}
    errors = []
    count = 0
    for rel, full, is_dir in walk_files(root, excluder, includer):
        if verbose and not json_output:
            sys.stderr.write("Checking: {}\n".format(rel))
        
        try:
            if is_dir:
                current[rel] = ("directory", 0)
            else:
                h = compute_hash(full, algorithm)
                size = os.path.getsize(full)
                current[rel] = (h, size)
            
            count += 1
            if not json_output and not verbose and count % 25 == 0:
                sys.stderr.write("\r  Verifying... {} items".format(count))
                sys.stderr.flush()
        except (OSError, IOError) as e:
            errors.append((rel, str(e)))

    if not json_output and not verbose:
        sys.stderr.write("\r{}\r".format(" " * 40))
        sys.stderr.flush()

    old_paths = set(old_entries.keys())
    new_paths = set(current.keys())

    added = sorted(new_paths - old_paths)
    removed = sorted(old_paths - new_paths)
    modified = []
    for path in sorted(old_paths & new_paths):
        old_h, old_sz = old_entries[path]
        new_h, new_sz = current[path]
        if old_h != new_h:
            modified.append({
                'path': path,
                'old_hash': old_h,
                'new_hash': new_h,
                'old_size': old_sz,
                'new_size': new_sz,
            })

    result = {
        'manifest': str(manifest_path),
        'root': str(Path(root).resolve()),
        'algorithm': algorithm,
        'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'summary': {
            'manifest_files': len(old_entries),
            'current_files': len(current),
            'unchanged': len(old_paths & new_paths) - len(modified),
            'modified': len(modified),
            'added': len(added),
            'removed': len(removed),
            'errors': len(errors),
        },
        'modified': modified,
        'added': added,
        'removed': removed,
        'errors': [{'path': p, 'error': e} for p, e in errors],
    }

    if stats:
        result['stats'] = _collect_stats(current, old_entries)

    if json_output:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_verify_report(result)
        if stats:
            _print_stats(result['stats'])

    return 1 if (added or removed or modified) else 0


def _collect_stats(current, manifest_entries):
    """Collect statistics by file extension."""
    stats = {}
    
    def add_to_stats(path, size, category):
        if path.endswith('/'):
            ext = '(directory)'
        else:
            ext = Path(path).suffix.lower() or '(no extension)'
        
        if ext not in stats:
            stats[ext] = {'count': 0, 'size': 0, 'types': {}}
        
        stats[ext]['count'] += 1
        stats[ext]['size'] += max(0, size)
        stats[ext]['types'][category] = stats[ext]['types'].get(category, 0) + 1

    # Use all paths from both current and manifest to get a complete picture
    all_paths = set(current.keys()) | set(manifest_entries.keys())
    for path in sorted(all_paths):
        if path in current:
            h, size = current[path]
            if path in manifest_entries:
                old_h, old_s = manifest_entries[path]
                if h == old_h:
                    add_to_stats(path, size, 'unchanged')
                else:
                    add_to_stats(path, size, 'modified')
            else:
                add_to_stats(path, size, 'added')
        else:
            _, size = manifest_entries[path]
            add_to_stats(path, size, 'removed')
            
    return stats


def _print_stats(stats):
    """Print statistics report."""
    print("{}Statistics by extension:{}".format(Color.BOLD, Color.RESET))
    print("  {:16} {:>8} {:>12}  {}".format("Extension", "Count", "Size", "Status"))
    print("  " + "-" * 50)
    
    # Sort by count descending
    for ext in sorted(stats.keys(), key=lambda x: stats[x]['count'], reverse=True):
        s = stats[ext]
        size_str = "{:.1f} KB".format(s['size'] / 1024) if s['size'] > 1024 else "{} B".format(s['size'])
        
        # Detail status
        status_parts = []
        if s['types'].get('unchanged'): status_parts.append("{} ok".format(s['types']['unchanged']))
        if s['types'].get('modified'): status_parts.append("{}{} mod{}".format(Color.YELLOW, s['types']['modified'], Color.RESET))
        if s['types'].get('added'): status_parts.append("{}{} add{}".format(Color.CYAN, s['types']['added'], Color.RESET))
        if s['types'].get('removed'): status_parts.append("{}{} rem{}".format(Color.RED, s['types']['removed'], Color.RESET))
        
        print("  {:16} {:>8} {:>12}  ({})".format(
            ext, s['count'], size_str, ", ".join(status_parts)))
    print()


def operation_diff(old_path, new_path, json_output=False):
    """Compare two manifest files."""
    old_entries, _ = read_manifest(old_path)
    new_entries, _ = read_manifest(new_path)

    old_paths = set(old_entries.keys())
    new_paths = set(new_entries.keys())

    added = sorted(new_paths - old_paths)
    removed = sorted(old_paths - new_paths)
    modified = sorted(
        p for p in (old_paths & new_paths)
        if old_entries[p][0] != new_entries[p][0]
    )

    if json_output:
        print(json.dumps({
            'old': str(old_path),
            'new': str(new_path),
            'summary': {
                'modified': len(modified),
                'added': len(added),
                'removed': len(removed),
            },
            'modified': modified,
            'added': added,
            'removed': removed,
        }, ensure_ascii=False, indent=2))
    else:
        for p in modified:
            print("{}M{} {}".format(Color.YELLOW, Color.RESET, p))
        for p in added:
            print("{}+{} {}".format(Color.CYAN, Color.RESET, p))
        for p in removed:
            print("{}-{} {}".format(Color.RED, Color.RESET, p))
        if not (modified or added or removed):
            print("{}No differences.{}".format(Color.GREEN, Color.RESET))

    return 1 if (added or removed or modified) else 0


def _print_verify_report(result):
    s = result['summary']
    print()
    print("{}File integrity verification{}".format(Color.BOLD, Color.RESET))
    print("  Manifest : {}".format(result['manifest']))
    print("  Root     : {}".format(result['root']))
    print("  Algorithm: {}".format(result['algorithm']))
    print("  Checked  : {}".format(result['checked_at']))
    print()
    print("  {}Unchanged{}: {:>5}".format(Color.GREEN, Color.RESET, s['unchanged']))
    print("  {}Modified {}: {:>5}".format(Color.YELLOW, Color.RESET, s['modified']))
    print("  {}Added    {}: {:>5}".format(Color.CYAN, Color.RESET, s['added']))
    print("  {}Removed  {}: {:>5}".format(Color.RED, Color.RESET, s['removed']))
    if s['errors']:
        print("  {}Errors   {}: {:>5}".format(Color.RED, Color.RESET, s['errors']))
    print()

    if result['modified']:
        print("{}{}Modified files:{}".format(Color.BOLD, Color.YELLOW, Color.RESET))
        for m in result['modified']:
            print("  {}M{} {}".format(Color.YELLOW, Color.RESET, m['path']))
            print("      {}old:{} {}  {} bytes".format(
                Color.GRAY, Color.RESET, m['old_hash'][:16] + '...', m['old_size']))
            print("      {}new:{} {}  {} bytes".format(
                Color.GRAY, Color.RESET, m['new_hash'][:16] + '...', m['new_size']))
        print()

    if result['added']:
        print("{}{}Added files:{}".format(Color.BOLD, Color.CYAN, Color.RESET))
        for p in result['added']:
            print("  {}+{} {}".format(Color.CYAN, Color.RESET, p))
        print()

    if result['removed']:
        print("{}{}Removed files:{}".format(Color.BOLD, Color.RED, Color.RESET))
        for p in result['removed']:
            print("  {}-{} {}".format(Color.RED, Color.RESET, p))
        print()

    if result['errors']:
        print("{}{}Errors:{}".format(Color.BOLD, Color.RED, Color.RESET))
        for e in result['errors']:
            print("  ! {}: {}".format(e['path'], e['error']))
        print()

    if not (result['modified'] or result['added'] or result['removed']):
        print("{}{}OK: no differences detected.{}".format(
            Color.BOLD, Color.GREEN, Color.RESET))
    else:
        print("{}{}DIFF: changes detected.{}".format(
            Color.BOLD, Color.YELLOW, Color.RESET))
    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def cmd_init(args):
    config_path = Path(args.config)
    if config_path.exists() and not args.force:
        sys.stderr.write(
            "error: {} already exists. Use --force to overwrite.\n".format(config_path))
        return 2
    config_path.write_text(DEFAULT_CONFIG, encoding='utf-8')
    print("Created config file: {}".format(config_path))
    print("Edit the [exclude] section to match your project.")
    return 0


def cmd_generate(args):
    config = parse_config(args.config)
    if args.algorithm:
        config['settings']['algorithm'] = args.algorithm
    output = args.output or config['settings'].get('manifest_file', 'MANIFEST.sha256')

    # Always exclude the manifest file itself
    mb = Path(output).name
    if mb not in config['exclude']:
        config['exclude'].append(mb)

    if not args.quiet:
        print("Generating manifest...")
        print("  Root      : {}".format(Path(args.root).resolve()))
        print("  Algorithm : {}".format(config['settings']['algorithm']))
        print("  Output    : {}".format(output))

    count, errors = operation_generate(args.root, config, output, quiet=args.quiet)
    if not args.quiet:
        print("Done. {} files hashed.".format(count) +
              (" ({} errors)".format(errors) if errors else ""))
    return 0


def cmd_verify(args):
    config = parse_config(args.config)
    manifest = args.manifest or config['settings'].get('manifest_file', 'MANIFEST.sha256')
    if not Path(manifest).exists():
        sys.stderr.write("error: manifest file not found: {}\n".format(manifest))
        return 2
    mb = Path(manifest).name
    if mb not in config['exclude']:
        config['exclude'].append(mb)
    return operation_verify(args.root, config, manifest, 
                            json_output=args.json, stats=args.stats, verbose=args.verbose)


def cmd_diff(args):
    for p in (args.old, args.new):
        if not Path(p).exists():
            sys.stderr.write("error: file not found: {}\n".format(p))
            return 2
    return operation_diff(args.old, args.new, json_output=args.json)


def build_parser():
    parser = argparse.ArgumentParser(
        prog='ckt.py',
        description='File integrity manifest tool for software delivery verification.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  ckt.py init                       Create default config file
  ckt.py generate                   Generate MANIFEST.sha256
  ckt.py verify                     Verify against MANIFEST.sha256
  ckt.py diff old.txt new.txt       Compare two manifest files
  ckt.py verify --json > result.json   Output as JSON

Exit codes:
  0  success, no differences
  1  differences detected (verify / diff)
  2  error (missing file, bad config, etc.)
"""
    )
    parser.add_argument('--version', action='version',
                        version='%(prog)s {}'.format(__version__))
    parser.add_argument('--no-color', action='store_true',
                        help='disable colored output')

    sub = parser.add_subparsers(dest='command', metavar='COMMAND')

    p_init = sub.add_parser('init', help='create default config file')
    p_init.add_argument('--config', default='manifest.ini', help='config file path')
    p_init.add_argument('--force', action='store_true', help='overwrite existing')
    p_init.set_defaults(func=cmd_init)

    p_gen = sub.add_parser('generate', aliases=['gen'], help='create manifest')
    p_gen.add_argument('--config', default='manifest.ini', help='config file path')
    p_gen.add_argument('--root', default='.', help='root directory to scan')
    p_gen.add_argument('--output', '-o', help='output manifest file path')
    p_gen.add_argument('--algorithm', '-a',
                       choices=['md5', 'sha1', 'sha256', 'sha512', 'blake2b'],
                       help='hash algorithm (overrides config)')
    p_gen.add_argument('--quiet', '-q', action='store_true', help='suppress progress')
    p_gen.set_defaults(func=cmd_generate)

    p_ver = sub.add_parser('verify', help='verify against manifest')
    p_ver.add_argument('--config', default='manifest.ini', help='config file path')
    p_ver.add_argument('--root', default='.', help='root directory to scan')
    p_ver.add_argument('--manifest', '-m', help='manifest file path')
    p_ver.add_argument('--json', action='store_true', help='output result as JSON')
    p_ver.add_argument('--stats', action='store_true', help='show statistics by extension')
    p_ver.add_argument('--verbose', '-v', action='store_true', help='show file names during verification')
    p_ver.set_defaults(func=cmd_verify)

    p_diff = sub.add_parser('diff', help='compare two manifest files')
    p_diff.add_argument('old', help='old manifest file')
    p_diff.add_argument('new', help='new manifest file')
    p_diff.add_argument('--json', action='store_true', help='output as JSON')
    p_diff.set_defaults(func=cmd_diff)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 2

    if args.no_color or not supports_color():
        Color.disable()

    try:
        return args.func(args)
    except KeyboardInterrupt:
        sys.stderr.write("\nAborted.\n")
        return 130
    except RuntimeError as e:
        sys.stderr.write("error: {}\n".format(e))
        return 2
    except Exception as e:
        sys.stderr.write("unexpected error: {}\n".format(e))
        return 2


if __name__ == '__main__':
    sys.exit(main())
