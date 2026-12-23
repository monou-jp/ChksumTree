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
    python ckt.py list                  Show which files would be tracked
    python ckt.py keygen -o ckt.key     Create a key for signed manifests

License: BSD 3-Clause
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

__version__ = "1.1.0"
__author__ = "monou.jp"
__license__ = "BSD-3-Clause"


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EXIT_OK = 0          # no differences
EXIT_DIFF = 1        # differences detected
EXIT_ERROR = 2       # usage / IO error, or files that could not be read
EXIT_TAMPERED = 3    # manifest signature or digest check failed

SUPPORTED_ALGORITHMS = (
    'md5', 'sha1', 'sha224', 'sha256', 'sha384', 'sha512',
    'sha3_256', 'sha3_512', 'blake2b', 'blake2s',
)
WEAK_ALGORITHMS = ('md5', 'sha1')

# Used to guess the algorithm of plain sha256sum-style files without metadata
_HASH_LENGTH_GUESS = {
    32: 'md5', 40: 'sha1', 56: 'sha224', 64: 'sha256',
    96: 'sha384', 128: 'sha512',
}

SYMLINK_MODES = ('record', 'follow')

DIR_MARK = 'directory'
SPECIAL_MARK = 'special'
LINK_PREFIX = 'symlink:'
SIGNATURE_PREFIX = b'# signature:'
SIGNATURE_SCHEME = 'hmac-sha256'
KEY_ENV = 'CKT_HMAC_KEY'


# ---------------------------------------------------------------------------
# Default configuration
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = """# manifest.ini configuration file
#
# Pattern syntax (subset of .gitignore):
#   *.ext           files with extension
#   name/           directory named 'name' (anywhere)
#   path/to/file    specific relative path from root
#   /name           'name' at the root only
#   **/pattern      recursive match
#   prefix*         prefix match
#   !pattern        re-include something excluded by an earlier pattern
#                   (a file inside an excluded directory cannot be re-included)
#
# Lines starting with # are comments. Blank lines are ignored.
# Text after " #" (whitespace + #) is an inline comment. Use \\# for a literal #.

[settings]
algorithm = sha256
manifest_file = MANIFEST.sha256
# How symbolic links are handled:
#   record  store the link target, never read through the link (default, safer)
#   follow  hash the content of the linked file (v1.0 behavior)
symlinks = record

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

# --- Manifest / key files ---
MANIFEST.sha256
MANIFEST.sha256.json
*.key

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
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
                return True
            return False
        except Exception:
            return False
    return True


def warn(msg):
    sys.stderr.write("{}warning:{} {}\n".format(Color.YELLOW, Color.RESET, msg))


class Progress:
    """Single-line progress counter on stderr (only when stderr is a TTY)."""

    def __init__(self, label, enabled=True):
        self.label = label
        self.count = 0
        self.enabled = enabled and hasattr(sys.stderr, 'isatty') and sys.stderr.isatty()

    def tick(self):
        self.count += 1
        if self.enabled and self.count % 25 == 0:
            sys.stderr.write("\r  {}... {} items".format(self.label, self.count))
            sys.stderr.flush()

    def done(self):
        if self.enabled and self.count >= 25:
            sys.stderr.write("\r{}\r".format(" " * 40))
            sys.stderr.flush()


# ---------------------------------------------------------------------------
# Config file parser (simple INI subset)
# ---------------------------------------------------------------------------

def _strip_inline_comment(text):
    """Remove an inline ' # comment' and unescape '\\#' to '#'."""
    out = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == '\\' and i + 1 < len(text) and text[i + 1] == '#':
            out.append('\\#')
            i += 2
            continue
        if c == '#' and i > 0 and text[i - 1] in ' \t':
            break
        out.append(c)
        i += 1
    result = ''.join(out).rstrip()
    # A leading '\#' must stay escaped so the pattern layer sees a literal '#'
    if result.startswith('\\#'):
        return '\\#' + result[2:].replace('\\#', '#')
    return result.replace('\\#', '#')


def default_config():
    return {
        'settings': {
            'algorithm': 'sha256',
            'manifest_file': 'MANIFEST.sha256',
            'symlinks': 'record',
        },
        'exclude': [],
        'include': [],
        'exclude_paths': set(),
        'found': False,
    }


def parse_config(path):
    """Parse INI-like config with [settings], [exclude], [include] sections."""
    config = default_config()
    p = Path(path)
    if not p.exists():
        return config
    config['found'] = True

    current = None
    try:
        # utf-8-sig: tolerate the BOM that Windows Notepad adds
        with p.open('r', encoding='utf-8-sig') as f:
            for lineno, raw in enumerate(f, 1):
                stripped = raw.rstrip('\r\n').strip()
                if not stripped or stripped.startswith('#'):
                    continue
                if stripped.startswith('[') and stripped.endswith(']'):
                    current = stripped[1:-1].strip().lower()
                    if current not in ('settings', 'exclude', 'include'):
                        warn("{}:{}: unknown section [{}] ignored".format(
                            path, lineno, current))
                    continue
                value = _strip_inline_comment(stripped)
                if not value:
                    continue
                if current == 'settings':
                    if '=' in value:
                        key, _, val = value.partition('=')
                        config['settings'][key.strip().lower()] = val.strip()
                    else:
                        warn("{}:{}: expected 'key = value' in [settings]".format(
                            path, lineno))
                elif current in ('exclude', 'include'):
                    config[current].append(value)
    except (OSError, UnicodeDecodeError) as e:
        raise RuntimeError("Cannot read config file {}: {}".format(path, e))
    return config


def normalize_algorithm(name):
    """Return a supported hashlib name for 'SHA-256', 'sha3-256', etc."""
    a = (name or '').strip().lower()
    for cand in (a, a.replace('-', ''), a.replace('-', '_')):
        if cand in SUPPORTED_ALGORITHMS:
            try:
                hashlib.new(cand)
            except ValueError:
                break
            return cand
    raise RuntimeError("Unsupported hash algorithm: {!r} (choose from {})".format(
        name, ', '.join(SUPPORTED_ALGORITHMS)))


def normalize_symlink_mode(mode):
    m = (mode or 'record').strip().lower()
    if m not in SYMLINK_MODES:
        raise RuntimeError("Invalid symlinks setting: {!r} (choose from {})".format(
            mode, ', '.join(SYMLINK_MODES)))
    return m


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
        p = p.rstrip('/')
        if not p:
            return None

    # Leading slash = anchored to root (we strip it; anchoring decided below)
    if p.startswith('/'):
        p = p.lstrip('/')
        anchored = True
    else:
        # A pattern containing '/' (other than trailing) is path-relative;
        # one without '/' matches at any depth.
        anchored = '/' in p
    if not p:
        return None

    out = []
    i = 0
    n = len(p)
    while i < n:
        c = p[i]
        if c == '*':
            if i + 1 < n and p[i + 1] == '*':
                # ** = any depth
                if i + 2 < n and p[i + 2] == '/':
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
        elif c == '[':
            # Bracket expression: find the closing ']'
            j = i + 1
            if j < n and p[j] in '!^':
                j += 1
            if j < n and p[j] == ']':
                j += 1  # ']' right after '[' is a literal member
            while j < n and p[j] != ']':
                j += 1
            if j >= n:
                # No closing bracket: treat '[' literally, keep the rest
                out.append('\\[')
                i += 1
                continue
            body = p[i + 1:j]
            negate = body[:1] in ('!', '^')
            if negate:
                body = body[1:]
            body = body.replace('\\', '\\\\')
            out.append('[' + ('^' if negate else '') + body + ']')
            i = j + 1
        else:
            out.append(re.escape(c) if c != '/' else '/')
            i += 1

    body = ''.join(out)
    prefix = '^' if anchored else '(?:^|.*/)'
    suffix = '/' if is_dir_only else '(?:$|/)'
    try:
        return re.compile(prefix + body + suffix)
    except re.error:
        return None


class PatternMatcher:
    """Match relative POSIX-style paths against .gitignore-style rules.

    Rules are evaluated in order and the last matching rule wins, so a
    later '!pattern' re-includes a path excluded by an earlier pattern.
    """

    def __init__(self, patterns, literal_paths=None):
        self._rules = []
        for pat in patterns:
            negate = False
            pat = pat.strip()
            if pat.startswith('\\!') or pat.startswith('\\#'):
                pat = pat[1:]          # escaped literal leading ! or #
            elif pat.startswith('!'):
                negate = True
                pat = pat[1:]
            rx = _pattern_to_regex(pat)
            if rx is not None:
                self._rules.append((rx, negate))
        self._literal = set(literal_paths or ())

    def __bool__(self):
        return bool(self._rules) or bool(self._literal)

    def matches(self, rel_path, is_dir=False):
        p = rel_path.replace('\\', '/').rstrip('/')
        if p in self._literal:
            return True
        if not self._rules:
            return False
        # For directory tests, add trailing slash so dir-only patterns match
        candidates = (p, p + '/') if is_dir else (p,)
        result = False
        for rx, negate in self._rules:
            for c in candidates:
                if rx.search(c):
                    result = not negate
                    break
        return result


def build_matchers(config):
    excluder = PatternMatcher(config['exclude'], config.get('exclude_paths'))
    includer = PatternMatcher(config['include'])
    return excluder, includer


# ---------------------------------------------------------------------------
# File system traversal and hashing
# ---------------------------------------------------------------------------

def _nfc(s):
    """Normalize to NFC so manifests match across macOS / Linux / Windows."""
    return unicodedata.normalize('NFC', s)


def _is_link(path):
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, 'isjunction', None)  # Python 3.12+
    if isjunction is not None:
        try:
            return isjunction(path)
        except OSError:
            return False
    return False


def walk_files(root, excluder, includer, errors=None, symlinks='record'):
    """Yield (rel_posix_path, full_path, kind) for items under root.

    kind is one of 'file', 'dir', 'link', 'special'.
    Directories are yielded with a trailing '/' in rel_posix_path.
    Directories matching excluder are pruned (not descended into).
    Symbolic links are never traversed. With symlinks='follow' a link to a
    regular file is reported as 'file' (its content gets hashed); everything
    else that is a link is reported as 'link'.
    If includer has patterns, only items matching it are yielded.
    Traversal errors are appended to `errors` as (rel_path, message).
    """
    root_str = os.path.realpath(str(root))

    def rel_of(path):
        r = os.path.relpath(path, root_str).replace('\\', '/')
        return '' if r == '.' else _nfc(r)

    def on_error(e):
        if errors is not None:
            errors.append((rel_of(getattr(e, 'filename', '') or root_str) or '.',
                           e.strerror or str(e)))

    for dirpath, dirnames, filenames in os.walk(root_str, onerror=on_error,
                                                followlinks=False):
        rel_dir = rel_of(dirpath)

        # Prune directories in place; links to directories are not descended
        kept = []
        links = []
        for d in dirnames:
            rel_d = (rel_dir + '/' + _nfc(d)) if rel_dir else _nfc(d)
            if excluder.matches(rel_d, is_dir=True):
                continue
            if _is_link(os.path.join(dirpath, d)):
                links.append(d)
                continue
            kept.append(d)
        dirnames[:] = sorted(kept)

        if rel_dir:
            if not includer or includer.matches(rel_dir, is_dir=True):
                yield rel_dir + '/', dirpath, 'dir'

        for d in sorted(links):
            rel = (rel_dir + '/' + _nfc(d)) if rel_dir else _nfc(d)
            if includer and not includer.matches(rel, is_dir=True):
                continue
            yield rel, os.path.join(dirpath, d), 'link'

        for fname in sorted(filenames):
            rel = (rel_dir + '/' + _nfc(fname)) if rel_dir else _nfc(fname)
            if excluder.matches(rel, is_dir=False):
                continue
            if includer and not includer.matches(rel, is_dir=False):
                continue
            full = os.path.join(dirpath, fname)
            try:
                st = os.lstat(full)
            except OSError as e:
                if errors is not None:
                    errors.append((rel, e.strerror or str(e)))
                continue
            if stat.S_ISLNK(st.st_mode):
                kind = 'link'
                if symlinks == 'follow':
                    try:
                        if stat.S_ISREG(os.stat(full).st_mode):
                            kind = 'file'
                    except OSError:
                        pass  # broken link: record as link
            elif stat.S_ISREG(st.st_mode):
                kind = 'file'
            else:
                # FIFO, socket, device: never open (opening a FIFO blocks)
                kind = 'special'
            yield rel, full, kind


def hash_file(filepath, algorithm='sha256', block_size=1 << 20):
    """Return (hex_digest, size_in_bytes) of a file, reading it once."""
    h = hashlib.new(algorithm)
    size = 0
    with open(filepath, 'rb') as f:
        while True:
            chunk = f.read(block_size)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def compute_hash(filepath, algorithm='sha256', block_size=65536):
    """Compute hash digest of a file (kept for backward compatibility)."""
    return hash_file(filepath, algorithm, block_size)[0]


def compute_entry(full, kind, algorithm):
    """Return the (hash_field, size) stored in a manifest for one item."""
    if kind == 'file':
        return hash_file(full, algorithm)
    if kind == 'dir':
        return DIR_MARK, 0
    if kind == 'link':
        target = os.readlink(full).replace('\\', '/')
        data = target.encode('utf-8', 'surrogateescape')
        return LINK_PREFIX + hashlib.new(algorithm, data).hexdigest(), len(data)
    return SPECIAL_MARK, 0


def scan_tree(root, config, algorithm, label, progress=True, verbose=False):
    """Hash every tracked item. Returns ({rel: (hash, size)}, [(rel, err)])."""
    excluder, includer = build_matchers(config)
    symlinks = normalize_symlink_mode(config['settings'].get('symlinks'))
    errors = []
    current = {}
    prog = Progress(label, enabled=progress and not verbose)
    for rel, full, kind in walk_files(root, excluder, includer, errors, symlinks):
        if verbose:
            sys.stderr.write("Checking: {}\n".format(rel))
        try:
            current[rel] = compute_entry(full, kind, algorithm)
        except (OSError, IOError) as e:
            errors.append((rel, e.strerror or str(e)))
        prog.tick()
    prog.done()
    return current, errors


def check_root(root):
    if not os.path.isdir(str(root)):
        raise RuntimeError("root directory not found: {}".format(root))


def exclude_file_in_root(config, root, path):
    """Exclude exactly `path` (e.g. the manifest itself) if it is under root."""
    if not path:
        return
    try:
        rel = os.path.relpath(os.path.realpath(str(path)),
                              os.path.realpath(str(root)))
    except ValueError:
        return  # different drive on Windows
    rel = rel.replace('\\', '/')
    if rel == '.' or rel == '..' or rel.startswith('../'):
        return
    config['exclude_paths'].add(_nfc(rel))


# ---------------------------------------------------------------------------
# Manifest format I/O
# ---------------------------------------------------------------------------
#
# Manifest format:
#   # comment lines with metadata at top
#   <hex_hash>  <size_bytes>  <relative/posix/path>
#
# Two spaces are used as separators (sha256sum convention extended with size).
# Paths containing '\', LF or CR are escaped ('\\', '\n', '\r') and the line
# is prefixed with a single '\' (same convention as GNU coreutils).
# A signed manifest ends with "# signature: hmac-sha256:<hex>", an HMAC over
# every byte before that line.
# ---------------------------------------------------------------------------

def _escape_path(p):
    if '\\' in p or '\n' in p or '\r' in p:
        return True, p.replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r')
    return False, p


def _unescape_path(p):
    out = []
    i = 0
    while i < len(p):
        c = p[i]
        if c == '\\' and i + 1 < len(p):
            nxt = p[i + 1]
            out.append({'n': '\n', 'r': '\r', '\\': '\\'}.get(nxt, '\\' + nxt))
            i += 2
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def _normalize_bytes(data):
    """Normalize BOM and CRLF so Git autocrlf / editors don't break checks."""
    if data.startswith(b'\xef\xbb\xbf'):
        data = data[3:]
    return data.replace(b'\r\n', b'\n')


def manifest_digest(path):
    """SHA-256 fingerprint of a manifest file (BOM/CRLF-insensitive)."""
    with open(path, 'rb') as f:
        return hashlib.sha256(_normalize_bytes(f.read())).hexdigest()


def _sign(body, key):
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def load_key(key_file=None):
    """Load an HMAC key from a file or the CKT_HMAC_KEY environment variable."""
    if key_file:
        try:
            with open(key_file, 'rb') as f:
                key = f.read().strip()
        except OSError as e:
            raise RuntimeError("cannot read key file {}: {}".format(key_file, e))
        if not key:
            raise RuntimeError("key file is empty: {}".format(key_file))
        return key
    env = os.environ.get(KEY_ENV)
    if env:
        return env.strip().encode('utf-8')
    return None


def check_signature(path, key=None):
    """Return 'valid', 'invalid', 'unsigned' or 'unchecked' (signed, no key)."""
    with open(path, 'rb') as f:
        data = _normalize_bytes(f.read())
    lines = data.split(b'\n')
    sig_idx = None
    for idx in range(len(lines) - 1, -1, -1):
        if lines[idx].startswith(SIGNATURE_PREFIX):
            sig_idx = idx
            break
    if sig_idx is None:
        return 'unsigned'
    if key is None:
        return 'unchecked'
    # Nothing but blank lines may follow the signature
    if any(l.strip() for l in lines[sig_idx + 1:]):
        return 'invalid'
    value = lines[sig_idx][len(SIGNATURE_PREFIX):].strip().decode('ascii', 'replace')
    scheme, _, sig = value.partition(':')
    if scheme != SIGNATURE_SCHEME or not sig:
        return 'invalid'
    body = b'\n'.join(lines[:sig_idx]) + b'\n'
    expected = _sign(body, key).encode('ascii')
    given = sig.strip().encode('utf-8', 'replace')
    return 'valid' if hmac.compare_digest(expected, given) else 'invalid'


def write_manifest(path, entries, algorithm, root, key=None, symlinks='record'):
    """Write manifest file atomically. entries: iterable of (rel, hash, size).

    Returns the manifest digest (see manifest_digest()).
    """
    ts = datetime.now(timezone.utc).isoformat(timespec='seconds')
    entries = list(entries)
    lines = [
        "# ckt.py v{}".format(__version__),
        "# algorithm: {}".format(algorithm),
        "# symlinks: {}".format(symlinks),
        "# generated: {}".format(ts),
        "# root: {}".format(Path(root).resolve().as_posix()),
        "# files: {}".format(len(entries)),
        "#",
        "# Format: <hash>  <size>  <relative_path>",
        "#",
    ]
    for rel, h, size in entries:
        escaped, p = _escape_path(rel)
        lines.append("{}{}  {}  {}".format('\\' if escaped else '', h, size, p))
    body = ('\n'.join(lines) + '\n').encode('utf-8', 'surrogateescape')
    if key is not None:
        body += "# signature: {}:{}\n".format(SIGNATURE_SCHEME, _sign(body, key)).encode('ascii')

    target = os.path.abspath(str(path))
    directory = os.path.dirname(target) or '.'
    fd, tmp = tempfile.mkstemp(prefix='.ckt-', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(body)
        if os.name != 'nt':
            # mkstemp creates 0600; use the usual umask-based permissions
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp, 0o666 & ~umask)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return hashlib.sha256(body).hexdigest()


def read_manifest(path):
    """Read manifest file. Returns (entries_dict, metadata_dict).

    entries_dict: {rel_path: (hash, size)}  (size is -1 when unknown)
    metadata_dict: parsed from # key: value comments
    """
    entries = {}
    meta = {}
    meta_re = re.compile(r'^#\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+?)\s*$')
    with open(path, 'r', encoding='utf-8-sig', errors='surrogateescape',
              newline='') as f:
        content = f.read()
    for line in content.replace('\r\n', '\n').split('\n'):
        if not line:
            continue
        if line.startswith('#'):
            m = meta_re.match(line)
            if m:
                meta[m.group(1).lower()] = m.group(2)
            continue
        escaped = line.startswith('\\')
        if escaped:
            line = line[1:]
        # Parse data line: hash<2sp>size<2sp>path  OR  hash<2sp>path
        #                  OR sha256sum binary mode: hash<sp>*path
        idx1 = line.find('  ')
        if idx1 < 0:
            idx_bin = line.find(' *')
            if idx_bin < 0:
                continue
            hash_val, size, path_str = line[:idx_bin], -1, line[idx_bin + 2:]
        else:
            hash_val = line[:idx1]
            rest = line[idx1 + 2:]
            idx2 = rest.find('  ')
            size, path_str = -1, rest
            if idx2 >= 0:
                try:
                    size = int(rest[:idx2])
                    path_str = rest[idx2 + 2:]
                except ValueError:
                    pass  # middle field is not a number: path with spaces
        if escaped:
            path_str = _unescape_path(path_str)
        entries[_nfc(path_str)] = (hash_val.lower(), size)
    return entries, meta


def guess_algorithm(entries):
    for h, _ in entries.values():
        if h in (DIR_MARK, SPECIAL_MARK):
            continue
        if h.startswith(LINK_PREFIX):
            h = h[len(LINK_PREFIX):]
        return _HASH_LENGTH_GUESS.get(len(h))
    return None


# ---------------------------------------------------------------------------
# Core operations
# ---------------------------------------------------------------------------

def operation_generate(root, config, output_path, quiet=False, key=None):
    """Generate manifest from current state of root directory.

    Returns (item_count, error_count, manifest_digest).
    """
    check_root(root)
    algorithm = normalize_algorithm(config['settings'].get('algorithm', 'sha256'))
    symlinks = normalize_symlink_mode(config['settings'].get('symlinks'))
    config['settings']['symlinks'] = symlinks

    current, errors = scan_tree(root, config, algorithm, 'Hashing', progress=not quiet)
    entries = sorted((rel, h, size) for rel, (h, size) in current.items())
    digest = write_manifest(output_path, entries, algorithm, root, key=key,
                            symlinks=symlinks)

    for rel, err in errors:
        warn("cannot read {}: {}".format(rel, err))

    return len(entries), len(errors), digest


def _under_any(path, error_paths):
    for e in error_paths:
        if e == '.' or path == e or path.rstrip('/') == e.rstrip('/') \
                or path.startswith(e.rstrip('/') + '/'):
            return True
    return False


def compare_entries(old_entries, current, error_paths=()):
    """Return (modified, added, removed) between two {path: (hash, size)}."""
    old_paths = set(old_entries)
    new_paths = set(current)
    added = sorted(new_paths - old_paths)
    # Items we failed to read are reported as errors, not as removed
    removed = sorted(p for p in old_paths - new_paths
                     if not _under_any(p, error_paths))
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
    return modified, added, removed


def operation_verify(root, config, manifest_path, json_output=False, stats=False,
                     verbose=False, quiet=False, report_path=None, key=None,
                     expect_digest=None, symlinks_override=None):
    """Verify current state against a stored manifest. Returns exit code."""
    check_root(root)
    digest = manifest_digest(manifest_path)
    if expect_digest:
        if digest != expect_digest.strip().lower():
            sys.stderr.write(
                "{}error: manifest digest mismatch{} (expected {}, got {}). "
                "The manifest file itself may have been replaced.\n".format(
                    Color.RED, Color.RESET, expect_digest.strip().lower(), digest))
            return EXIT_TAMPERED

    signature = check_signature(manifest_path, key)
    if key is not None and signature != 'valid':
        sys.stderr.write(
            "{}error: manifest signature is {}{}. The manifest file may have been "
            "modified, or the key is wrong.\n".format(
                Color.RED, 'missing' if signature == 'unsigned' else 'INVALID',
                Color.RESET))
        return EXIT_TAMPERED

    old_entries, meta = read_manifest(manifest_path)
    algorithm = meta.get('algorithm') or guess_algorithm(old_entries) \
        or config['settings'].get('algorithm', 'sha256')
    algorithm = normalize_algorithm(algorithm)

    # Use the symlink mode the manifest was created with. Manifests written by
    # v1.0 have metadata but no 'symlinks' key: they followed file links.
    if symlinks_override:
        symlinks = symlinks_override
    elif 'symlinks' in meta:
        symlinks = meta['symlinks']
    elif 'algorithm' in meta:
        symlinks = 'follow'
    else:
        symlinks = config['settings'].get('symlinks', 'record')
    config['settings']['symlinks'] = normalize_symlink_mode(symlinks)

    current, errors = scan_tree(root, config, algorithm, 'Verifying',
                                progress=not (json_output or quiet), verbose=verbose)
    modified, added, removed = compare_entries(
        old_entries, current, [p for p, _ in errors])

    result = {
        'manifest': str(manifest_path),
        'manifest_digest': digest,
        'signature': signature,
        'root': str(Path(root).resolve()),
        'algorithm': algorithm,
        'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'summary': {
            'manifest_files': len(old_entries),
            'current_files': len(current),
            'unchanged': len(set(old_entries) & set(current)) - len(modified),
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

    if report_path:
        with open(report_path, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
            f.write('\n')

    if json_output:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif not quiet:
        _print_verify_report(result)
        if stats:
            _print_stats(result['stats'])
    elif added or removed or modified or errors:
        s = result['summary']
        sys.stderr.write("DIFF: {} modified, {} added, {} removed, {} errors\n".format(
            s['modified'], s['added'], s['removed'], s['errors']))

    if added or removed or modified:
        return EXIT_DIFF
    if errors:
        return EXIT_ERROR
    return EXIT_OK


def _human_size(n):
    n = max(0, n)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return "{} B".format(n) if unit == 'B' else "{:.1f} {}".format(n, unit)
        n /= 1024.0
    return "{:.1f} TB".format(n)


def _collect_stats(current, manifest_entries):
    """Collect statistics by file extension."""
    stats = {}

    def add_to_stats(path, size, category, h):
        if path.endswith('/'):
            ext = '(directory)'
        elif h.startswith(LINK_PREFIX):
            ext = '(symlink)'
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
                old_h, _ = manifest_entries[path]
                add_to_stats(path, size, 'unchanged' if h == old_h else 'modified', h)
            else:
                add_to_stats(path, size, 'added', h)
        else:
            h, size = manifest_entries[path]
            add_to_stats(path, size, 'removed', h)

    return stats


def _print_stats(stats):
    """Print statistics report."""
    print("{}Statistics by extension:{}".format(Color.BOLD, Color.RESET))
    print("  {:16} {:>8} {:>12}  {}".format("Extension", "Count", "Size", "Status"))
    print("  " + "-" * 50)

    # Sort by count descending
    for ext in sorted(stats.keys(), key=lambda x: (-stats[x]['count'], x)):
        s = stats[ext]
        status_parts = []
        t = s['types']
        if t.get('unchanged'):
            status_parts.append("{} ok".format(t['unchanged']))
        if t.get('modified'):
            status_parts.append("{}{} mod{}".format(Color.YELLOW, t['modified'], Color.RESET))
        if t.get('added'):
            status_parts.append("{}{} add{}".format(Color.CYAN, t['added'], Color.RESET))
        if t.get('removed'):
            status_parts.append("{}{} rem{}".format(Color.RED, t['removed'], Color.RESET))

        print("  {:16} {:>8} {:>12}  ({})".format(
            ext, s['count'], _human_size(s['size']), ", ".join(status_parts)))
    print()


def operation_diff(old_path, new_path, json_output=False):
    """Compare two manifest files."""
    old_entries, old_meta = read_manifest(old_path)
    new_entries, new_meta = read_manifest(new_path)

    old_alg = old_meta.get('algorithm') or guess_algorithm(old_entries)
    new_alg = new_meta.get('algorithm') or guess_algorithm(new_entries)
    if old_alg and new_alg and old_alg.lower() != new_alg.lower():
        raise RuntimeError(
            "manifests use different algorithms ({} vs {}); every file would "
            "appear modified. Regenerate one of them with --algorithm.".format(
                old_alg, new_alg))

    modified_full, added, removed = compare_entries(old_entries, new_entries)
    modified = [m['path'] for m in modified_full]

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

    return EXIT_DIFF if (added or removed or modified) else EXIT_OK


def _print_verify_report(result):
    s = result['summary']
    print()
    print("{}File integrity verification{}".format(Color.BOLD, Color.RESET))
    print("  Manifest : {}".format(result['manifest']))
    print("  Digest   : {}".format(result['manifest_digest']))
    sig = result['signature']
    sig_text = {
        'valid': Color.GREEN + 'valid (HMAC-SHA256)' + Color.RESET,
        'unchecked': Color.YELLOW + 'present but NOT checked (use --key-file)' + Color.RESET,
        'unsigned': 'none',
    }.get(sig, sig)
    print("  Signature: {}".format(sig_text))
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

    def short(h):
        return h if len(h) <= 19 else h[:16] + '...'

    if result['modified']:
        print("{}{}Modified files:{}".format(Color.BOLD, Color.YELLOW, Color.RESET))
        for m in result['modified']:
            print("  {}M{} {}".format(Color.YELLOW, Color.RESET, m['path']))
            print("      {}old:{} {}  {} bytes".format(
                Color.GRAY, Color.RESET, short(m['old_hash']), m['old_size']))
            print("      {}new:{} {}  {} bytes".format(
                Color.GRAY, Color.RESET, short(m['new_hash']), m['new_size']))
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
        print("{}{}Errors (could not be verified):{}".format(Color.BOLD, Color.RED, Color.RESET))
        for e in result['errors']:
            print("  ! {}: {}".format(e['path'], e['error']))
        print()

    if result['modified'] or result['added'] or result['removed']:
        print("{}{}DIFF: changes detected.{}".format(Color.BOLD, Color.YELLOW, Color.RESET))
    elif result['errors']:
        print("{}{}INCOMPLETE: some items could not be verified.{}".format(
            Color.BOLD, Color.RED, Color.RESET))
    else:
        print("{}{}OK: no differences detected.{}".format(Color.BOLD, Color.GREEN, Color.RESET))
    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _load_config(args):
    config = parse_config(args.config)
    if not config['found'] and not getattr(args, 'quiet', False) \
            and not getattr(args, 'json', False):
        warn("config file {} not found; no exclude patterns are applied "
             "(run 'ckt.py init' to create one)".format(args.config))
    config['exclude'].extend(getattr(args, 'exclude', None) or [])
    config['include'].extend(getattr(args, 'include', None) or [])
    if getattr(args, 'symlinks', None):
        config['settings']['symlinks'] = args.symlinks
    return config


def cmd_init(args):
    config_path = Path(args.config)
    if config_path.exists() and not args.force:
        sys.stderr.write(
            "error: {} already exists. Use --force to overwrite.\n".format(config_path))
        return EXIT_ERROR
    config_path.write_text(DEFAULT_CONFIG, encoding='utf-8')
    print("Created config file: {}".format(config_path))
    print("Edit the [exclude] section to match your project.")
    return EXIT_OK


def cmd_generate(args):
    config = _load_config(args)
    if getattr(args, 'algorithm', None):
        config['settings']['algorithm'] = args.algorithm
    algorithm = normalize_algorithm(config['settings'].get('algorithm', 'sha256'))
    config['settings']['algorithm'] = algorithm
    output = args.output or config['settings'].get('manifest_file', 'MANIFEST.sha256')
    key_file = getattr(args, 'key_file', None)
    key = load_key(key_file)

    # Never hash the manifest we are writing, nor the signing key
    exclude_file_in_root(config, args.root, output)
    exclude_file_in_root(config, args.root, key_file)

    if algorithm in WEAK_ALGORITHMS:
        warn("{} is not collision resistant; use sha256 or stronger to detect "
             "deliberate tampering".format(algorithm))

    if not args.quiet:
        print("Generating manifest...")
        print("  Root      : {}".format(Path(args.root).resolve()))
        print("  Algorithm : {}".format(algorithm))
        print("  Output    : {}".format(output))
        print("  Signed    : {}".format('yes (HMAC-SHA256)' if key else 'no'))

    count, errors, digest = operation_generate(args.root, config, output,
                                               quiet=args.quiet, key=key)
    if not args.quiet:
        print("Done. {} items recorded.".format(count) +
              (" ({} errors)".format(errors) if errors else ""))
        print("  Manifest SHA-256: {}".format(digest))
        print("  Keep this value somewhere safe (e.g. the delivery document) and")
        print("  check it later with: ckt.py verify --expect-digest {}".format(digest))
    return EXIT_ERROR if errors else EXIT_OK


def cmd_verify(args):
    config = _load_config(args)
    manifest = args.manifest or config['settings'].get('manifest_file', 'MANIFEST.sha256')
    if not Path(manifest).exists():
        sys.stderr.write("error: manifest file not found: {}\n".format(manifest))
        return EXIT_ERROR
    key_file = getattr(args, 'key_file', None)
    report = getattr(args, 'report', None)
    exclude_file_in_root(config, args.root, manifest)
    exclude_file_in_root(config, args.root, report)
    exclude_file_in_root(config, args.root, key_file)
    return operation_verify(
        args.root, config, manifest,
        json_output=getattr(args, 'json', False),
        stats=getattr(args, 'stats', False),
        verbose=getattr(args, 'verbose', False),
        quiet=getattr(args, 'quiet', False),
        report_path=report,
        key=load_key(key_file),
        expect_digest=getattr(args, 'expect_digest', None),
        symlinks_override=getattr(args, 'symlinks', None),
    )


def cmd_diff(args):
    for p in (args.old, args.new):
        if not Path(p).exists():
            sys.stderr.write("error: file not found: {}\n".format(p))
            return EXIT_ERROR
    return operation_diff(args.old, args.new, json_output=args.json)


def cmd_list(args):
    config = _load_config(args)
    check_root(args.root)
    manifest = config['settings'].get('manifest_file', 'MANIFEST.sha256')
    exclude_file_in_root(config, args.root, manifest)
    excluder, includer = build_matchers(config)
    symlinks = normalize_symlink_mode(config['settings'].get('symlinks'))
    errors = []
    count = 0
    for rel, _, kind in walk_files(args.root, excluder, includer, errors, symlinks):
        if kind == 'dir' and not args.dirs:
            continue
        mark = {'file': ' ', 'dir': 'd', 'link': 'l', 'special': 's'}[kind]
        print("{} {}".format(mark, rel))
        count += 1
    for rel, err in errors:
        warn("cannot read {}: {}".format(rel, err))
    sys.stderr.write("{} items would be tracked.\n".format(count))
    return EXIT_ERROR if errors else EXIT_OK


def cmd_keygen(args):
    key = secrets.token_hex(32)
    if not args.output:
        print(key)
        return EXIT_OK
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if args.force else os.O_EXCL)
    try:
        fd = os.open(args.output, flags, 0o600)
    except FileExistsError:
        sys.stderr.write(
            "error: {} already exists. Use --force to overwrite.\n".format(args.output))
        return EXIT_ERROR
    with os.fdopen(fd, 'w') as f:
        f.write(key + '\n')
    print("Created key file: {}".format(args.output))
    print("Keep it OUTSIDE the delivered directory and do not hand it to the")
    print("party whose changes you want to detect.")
    return EXIT_OK


def _add_scan_args(p):
    p.add_argument('--config', default='manifest.ini', help='config file path')
    p.add_argument('--root', default='.', help='root directory to scan')
    p.add_argument('--exclude', '-x', action='append', metavar='PATTERN',
                   help='extra exclude pattern (repeatable, appended to config)')
    p.add_argument('--include', '-i', action='append', metavar='PATTERN',
                   help='extra include pattern (repeatable, appended to config)')
    p.add_argument('--symlinks', choices=SYMLINK_MODES,
                   help='symlink handling: record target (default) or follow')


def build_parser():
    parser = argparse.ArgumentParser(
        prog='ckt.py',
        description='File integrity manifest tool for software delivery verification.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  ckt.py init                          Create default config file
  ckt.py list                          Preview which files will be tracked
  ckt.py generate                      Generate MANIFEST.sha256
  ckt.py verify                        Verify against MANIFEST.sha256
  ckt.py verify --report result.json   Also save the result as JSON
  ckt.py diff old.txt new.txt          Compare two manifest files
  ckt.py keygen -o ../ckt.key          Create a signing key
  ckt.py generate --key-file ../ckt.key   Sign the manifest (HMAC-SHA256)

Exit codes:
  0  success, no differences
  1  differences detected (verify / diff)
  2  error (missing file, bad config, unreadable files, etc.)
  3  manifest signature / digest check failed (manifest may be tampered)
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
    _add_scan_args(p_gen)
    p_gen.add_argument('--output', '-o', help='output manifest file path')
    p_gen.add_argument('--algorithm', '-a', choices=SUPPORTED_ALGORITHMS,
                       help='hash algorithm (overrides config)')
    p_gen.add_argument('--key-file', '-k', metavar='FILE',
                       help='sign the manifest with HMAC-SHA256 using this key '
                            '(or set {})'.format(KEY_ENV))
    p_gen.add_argument('--quiet', '-q', action='store_true', help='suppress progress')
    p_gen.set_defaults(func=cmd_generate)

    p_ver = sub.add_parser('verify', help='verify against manifest')
    _add_scan_args(p_ver)
    p_ver.add_argument('--manifest', '-m', help='manifest file path')
    p_ver.add_argument('--json', action='store_true', help='output result as JSON')
    p_ver.add_argument('--report', '-r', metavar='FILE',
                       help='also write the JSON result to FILE (auto-excluded)')
    p_ver.add_argument('--stats', action='store_true', help='show statistics by extension')
    p_ver.add_argument('--verbose', '-v', action='store_true',
                       help='show file names during verification')
    p_ver.add_argument('--quiet', '-q', action='store_true',
                       help='no report; only a one-line summary on stderr when not OK')
    p_ver.add_argument('--key-file', '-k', metavar='FILE',
                       help='require a valid HMAC signature made with this key '
                            '(or set {})'.format(KEY_ENV))
    p_ver.add_argument('--expect-digest', metavar='SHA256',
                       help='require the manifest file to have this SHA-256 digest')
    p_ver.set_defaults(func=cmd_verify)

    p_diff = sub.add_parser('diff', help='compare two manifest files')
    p_diff.add_argument('old', help='old manifest file')
    p_diff.add_argument('new', help='new manifest file')
    p_diff.add_argument('--json', action='store_true', help='output as JSON')
    p_diff.set_defaults(func=cmd_diff)

    p_list = sub.add_parser('list', aliases=['ls'],
                            help='show which files would be tracked (no hashing)')
    _add_scan_args(p_list)
    p_list.add_argument('--dirs', action='store_true', help='also list directories')
    p_list.set_defaults(func=cmd_list)

    p_key = sub.add_parser('keygen', help='create a random key for signed manifests')
    p_key.add_argument('--output', '-o', metavar='FILE',
                       help='write the key to FILE (mode 600) instead of stdout')
    p_key.add_argument('--force', action='store_true', help='overwrite existing')
    p_key.set_defaults(func=cmd_keygen)

    return parser


def _make_streams_safe():
    """Avoid crashes on file names the console encoding cannot represent."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, 'reconfigure', None)  # Python 3.7+
        if reconfigure is not None:
            try:
                reconfigure(errors='backslashreplace')
            except Exception:
                pass


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return EXIT_ERROR

    _make_streams_safe()
    if args.no_color or not supports_color():
        Color.disable()

    try:
        return args.func(args)
    except KeyboardInterrupt:
        sys.stderr.write("\nAborted.\n")
        return 130
    except BrokenPipeError:
        return EXIT_ERROR
    except (RuntimeError, OSError) as e:
        sys.stderr.write("error: {}\n".format(e))
        return EXIT_ERROR
    except Exception as e:
        sys.stderr.write("unexpected error: {}: {}\n".format(type(e).__name__, e))
        return EXIT_ERROR


if __name__ == '__main__':
    sys.exit(main())
