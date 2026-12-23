import os
import shutil
import unittest
import tempfile
import json
import sys
from pathlib import Path

# Add project root to sys.path so we can import ckt.py
sys.path.append(str(Path(__file__).parent.parent))

import ckt

class TestCkt(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        self.config_path = self.root / "manifest.ini"
        
        # Create some files and directories
        (self.root / "dir1").mkdir()
        (self.root / "dir1" / "file1.txt").write_text("hello", encoding="utf-8")
        (self.root / "empty_dir").mkdir()
        (self.root / "file2.py").write_text("print('hi')", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_init(self):
        args = type('Args', (), {'config': str(self.config_path), 'force': False})
        ret = ckt.cmd_init(args)
        self.assertEqual(ret, 0)
        self.assertTrue(self.config_path.exists())
        self.assertIn("[exclude]", self.config_path.read_text())

    def test_generate_and_verify_success(self):
        # Init
        ckt.cmd_init(type('Args', (), {'config': str(self.config_path), 'force': False}))
        
        # Generate
        manifest_path = self.root / "MANIFEST.sha256"
        gen_args = type('Args', (), {
            'config': str(self.config_path),
            'root': str(self.root),
            'output': str(manifest_path),
            'algorithm': 'sha256',
            'quiet': True
        })
        ckt.cmd_generate(gen_args)
        self.assertTrue(manifest_path.exists())
        
        # Verify (no changes)
        ver_args = type('Args', (), {
            'config': str(self.config_path),
            'root': str(self.root),
            'manifest': str(manifest_path),
            'json': True,
            'stats': True,
            'verbose': False
        })
        
        # Capture stdout for JSON
        import io
        from contextlib import redirect_stdout
        f = io.StringIO()
        with redirect_stdout(f):
            ret = ckt.cmd_verify(ver_args)
        
        self.assertEqual(ret, 0)
        result = json.loads(f.getvalue())
        self.assertEqual(result['summary']['modified'], 0)
        self.assertEqual(result['summary']['added'], 0)
        self.assertEqual(result['summary']['removed'], 0)
        
        # Check if empty_dir is tracked in added/removed/modified or unchanged
        # In this case it should be in the results somewhere.
        # Let's check the stats which we enabled
        self.assertIn("(directory)", result['stats'])
        self.assertEqual(result['stats']['(directory)']['count'], 2) # dir1/ and empty_dir/

    def test_verify_detects_changes(self):
        ckt.cmd_init(type('Args', (), {'config': str(self.config_path), 'force': False}))
        manifest_path = self.root / "MANIFEST.sha256"
        ckt.cmd_generate(type('Args', (), {
            'config': str(self.config_path), 'root': str(self.root), 'output': str(manifest_path),
            'algorithm': 'sha256', 'quiet': True
        }))
        
        # Modify a file
        (self.root / "dir1" / "file1.txt").write_text("modified", encoding="utf-8")
        # Add a file
        (self.root / "new_file.txt").write_text("new", encoding="utf-8")
        # Remove a file
        (self.root / "file2.py").unlink()
        # Remove an empty dir
        (self.root / "empty_dir").rmdir()
        
        ver_args = type('Args', (), {
            'config': str(self.config_path), 'root': str(self.root), 'manifest': str(manifest_path),
            'json': True, 'stats': False, 'verbose': False
        })
        
        import io
        from contextlib import redirect_stdout
        f = io.StringIO()
        with redirect_stdout(f):
            ret = ckt.cmd_verify(ver_args)
            
        self.assertEqual(ret, 1)
        result = json.loads(f.getvalue())
        self.assertEqual(result['summary']['modified'], 1)
        self.assertEqual(result['summary']['added'], 1)
        self.assertEqual(result['summary']['removed'], 2) # file2.py and empty_dir/
        
        paths_removed = result['removed']
        self.assertIn("file2.py", paths_removed)
        self.assertIn("empty_dir/", paths_removed)

    def test_diff(self):
        ckt.cmd_init(type('Args', (), {'config': str(self.config_path), 'force': False}))
        m1 = self.root / "m1.txt"
        ckt.cmd_generate(type('Args', (), {
            'config': str(self.config_path), 'root': str(self.root), 'output': str(m1),
            'algorithm': 'sha256', 'quiet': True
        }))
        
        (self.root / "new.txt").write_text("new content")
        m2 = self.root / "m2.txt"
        ckt.cmd_generate(type('Args', (), {
            'config': str(self.config_path), 'root': str(self.root), 'output': str(m2),
            'algorithm': 'sha256', 'quiet': True
        }))
        
        diff_args = type('Args', (), {'old': str(m1), 'new': str(m2), 'json': True})
        import io
        from contextlib import redirect_stdout
        f = io.StringIO()
        with redirect_stdout(f):
            ret = ckt.cmd_diff(diff_args)
            
        self.assertEqual(ret, 1)
        result = json.loads(f.getvalue())
        self.assertIn("new.txt", result['added'])


def run_cli(*argv):
    """Run ckt.main() and capture (exit_code, stdout, stderr)."""
    import io
    from contextlib import redirect_stdout, redirect_stderr
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ckt.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class TestPatterns(unittest.TestCase):
    def m(self, patterns, path, is_dir=False):
        return ckt.PatternMatcher(patterns).matches(path, is_dir=is_dir)

    def test_basic_patterns(self):
        self.assertTrue(self.m(['*.log'], 'a/b/c.log'))
        self.assertTrue(self.m(['uploads/'], 'site/uploads', is_dir=True))
        self.assertFalse(self.m(['uploads/'], 'uploads'))  # a file, not a dir
        self.assertTrue(self.m(['/build'], 'build', is_dir=True))
        self.assertFalse(self.m(['/build'], 'src/build', is_dir=True))
        self.assertTrue(self.m(['docs/**/*.md'], 'docs/a/b/c.md'))
        self.assertTrue(self.m(['docs/**/*.md'], 'docs/c.md'))
        self.assertTrue(self.m(['file?.txt'], 'file1.txt'))
        self.assertTrue(self.m(['[ab].txt'], 'a.txt'))
        self.assertFalse(self.m(['[!ab].txt'], 'a.txt'))
        self.assertTrue(self.m(['[!ab].txt'], 'c.txt'))

    def test_negation_last_match_wins(self):
        pats = ['*.log', '!keep.log']
        self.assertTrue(self.m(pats, 'error.log'))
        self.assertFalse(self.m(pats, 'keep.log'))
        self.assertTrue(self.m(['*.log', '!keep.log', 'keep.log'], 'keep.log'))

    def test_unclosed_bracket_keeps_rest_of_pattern(self):
        self.assertTrue(self.m(['foo[bar'], 'foo[bar'))
        self.assertFalse(self.m(['foo[bar'], 'foo['))

    def test_regex_metacharacters_are_literal(self):
        self.assertTrue(self.m(['a+b.txt'], 'a+b.txt'))
        self.assertFalse(self.m(['a+b.txt'], 'aab.txt'))
        self.assertTrue(self.m(['\\!important'], '!important'))

    def test_literal_paths(self):
        m = ckt.PatternMatcher([], literal_paths={'out/MANIFEST.sha256'})
        self.assertTrue(m.matches('out/MANIFEST.sha256'))
        self.assertFalse(m.matches('MANIFEST.sha256'))


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, 'manifest.ini')

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_inline_comments(self):
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write("[settings]\nalgorithm = sha512   # strong\n"
                    "[exclude]\nuploads/        # user uploads\n"
                    "\\#literal\nfile#hash\n")
        c = ckt.parse_config(self.path)
        self.assertEqual(c['settings']['algorithm'], 'sha512')
        self.assertEqual(c['exclude'], ['uploads/', '\\#literal', 'file#hash'])

    def test_utf8_bom(self):
        with open(self.path, 'wb') as f:
            f.write(b'\xef\xbb\xbf[settings]\nalgorithm = sha512\n[exclude]\nuploads/\n')
        c = ckt.parse_config(self.path)
        self.assertEqual(c['settings']['algorithm'], 'sha512')
        self.assertEqual(c['exclude'], ['uploads/'])

    def test_normalize_algorithm(self):
        self.assertEqual(ckt.normalize_algorithm('SHA-256'), 'sha256')
        self.assertEqual(ckt.normalize_algorithm('sha3-256'), 'sha3_256')
        with self.assertRaises(RuntimeError):
            ckt.normalize_algorithm('shake_128')
        with self.assertRaises(RuntimeError):
            ckt.normalize_algorithm('nope')


class TestManifestFormat(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, 'M')

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_escaped_paths_roundtrip(self):
        names = ['plain.txt', 'back\\slash', 'new\nline', 'cr\rhere', 'two  spaces.txt',
                 '日本語/ファイル.txt']
        entries = [(n, 'ab' * 32, i) for i, n in enumerate(names)]
        ckt.write_manifest(self.path, entries, 'sha256', self.dir)
        got, meta = ckt.read_manifest(self.path)
        self.assertEqual(meta['algorithm'], 'sha256')
        for i, n in enumerate(names):
            self.assertEqual(got[n], ('ab' * 32, i))
        # a newline in a file name must not create a forged extra entry
        self.assertEqual(len(got), len(names))

    def test_crlf_and_bom_manifest(self):
        ckt.write_manifest(self.path, [('a.txt', 'ab' * 32, 1)], 'sha256', self.dir)
        with open(self.path, 'rb') as f:
            data = f.read()
        with open(self.path, 'wb') as f:
            f.write(b'\xef\xbb\xbf' + data.replace(b'\n', b'\r\n'))
        got, meta = ckt.read_manifest(self.path)
        self.assertEqual(got, {'a.txt': ('ab' * 32, 1)})
        self.assertEqual(meta['algorithm'], 'sha256')

    def test_sha256sum_compat(self):
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write('{}  a.txt\n{} *b.bin\n'.format('a' * 64, 'b' * 64))
        got, meta = ckt.read_manifest(self.path)
        self.assertEqual(got['a.txt'], ('a' * 64, -1))
        self.assertEqual(got['b.bin'], ('b' * 64, -1))
        self.assertEqual(ckt.guess_algorithm(got), 'sha256')

    def test_unicode_normalization(self):
        import unicodedata
        nfd = unicodedata.normalize('NFD', 'が.txt')
        ckt.write_manifest(self.path, [(nfd, 'ab' * 32, 1)], 'sha256', self.dir)
        got, _ = ckt.read_manifest(self.path)
        self.assertIn(unicodedata.normalize('NFC', 'が.txt'), got)

    def test_signature(self):
        key = b'secret'
        ckt.write_manifest(self.path, [('a.txt', 'ab' * 32, 1)], 'sha256', self.dir, key=key)
        self.assertEqual(ckt.check_signature(self.path, key), 'valid')
        self.assertEqual(ckt.check_signature(self.path, b'wrong'), 'invalid')
        self.assertEqual(ckt.check_signature(self.path, None), 'unchecked')
        # CRLF conversion (e.g. git autocrlf) must not break the signature
        with open(self.path, 'rb') as f:
            data = f.read()
        with open(self.path, 'wb') as f:
            f.write(data.replace(b'\n', b'\r\n'))
        self.assertEqual(ckt.check_signature(self.path, key), 'valid')
        # appending an entry after the signature is detected
        with open(self.path, 'ab') as f:
            f.write(('cd' * 32 + '  1  evil.txt\n').encode())
        self.assertEqual(ckt.check_signature(self.path, key), 'invalid')

    def test_unsigned(self):
        ckt.write_manifest(self.path, [('a.txt', 'ab' * 32, 1)], 'sha256', self.dir)
        self.assertEqual(ckt.check_signature(self.path, b'k'), 'unsigned')


class TestCli(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.root = os.path.join(self.dir, 'root')
        os.mkdir(self.root)
        self.cfg = os.path.join(self.dir, 'manifest.ini')
        self.manifest = os.path.join(self.dir, 'MANIFEST.sha256')
        self.write('app/main.py', 'print(1)')
        self.write('app/settings.py', 'DEBUG = False')
        self.write('uploads/photo.jpg', 'jpg')
        self.write('logs/keep.log', 'k')
        with open(self.cfg, 'w', encoding='utf-8') as f:
            f.write('[exclude]\nuploads/  # runtime data\n*.log\n!keep.log\n')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            f.write(text)

    def gen(self, *extra):
        return run_cli('generate', '--config', self.cfg, '--root', self.root,
                       '-o', self.manifest, '-q', *extra)

    def verify(self, *extra):
        return run_cli('verify', '--config', self.cfg, '--root', self.root,
                       '-m', self.manifest, '--json', *extra)

    def test_roundtrip_and_patterns(self):
        self.assertEqual(self.gen()[0], 0)
        entries, meta = ckt.read_manifest(self.manifest)
        self.assertIn('app/main.py', entries)
        self.assertIn('logs/keep.log', entries)          # re-included by !keep.log
        self.assertNotIn('uploads/photo.jpg', entries)   # inline comment handled
        self.assertEqual(meta['symlinks'], 'record')
        code, out, _ = self.verify()
        self.assertEqual(code, 0, out)

    def test_bad_root(self):
        code, _, err = run_cli('generate', '--config', self.cfg, '--root',
                               os.path.join(self.dir, 'missing'), '-o', self.manifest, '-q')
        self.assertEqual(code, 2)
        self.assertIn('root directory not found', err)

    def test_report_file_inside_root_is_excluded(self):
        self.gen()
        report = os.path.join(self.root, 'result.json')
        code, _, _ = run_cli('verify', '--config', self.cfg, '--root', self.root,
                             '-m', self.manifest, '-q', '--report', report)
        self.assertEqual(code, 0)
        with open(report, encoding='utf-8') as f:
            self.assertEqual(json.load(f)['summary']['added'], 0)

    def test_manifest_inside_root_excluded_by_exact_path(self):
        inside = os.path.join(self.root, 'app', 'MANIFEST.sha256')
        run_cli('generate', '--config', self.cfg, '--root', self.root, '-o', inside, '-q')
        self.write('other/MANIFEST.sha256', 'same name, different file')
        entries, _ = ckt.read_manifest(inside)
        self.assertNotIn('app/MANIFEST.sha256', entries)
        code, _, _ = run_cli('verify', '--config', self.cfg, '--root', self.root,
                             '-m', inside, '-q')
        self.assertEqual(code, 1)  # other/MANIFEST.sha256 was added

    def test_cli_exclude_include(self):
        self.gen('-x', 'app/settings.py')
        entries, _ = ckt.read_manifest(self.manifest)
        self.assertNotIn('app/settings.py', entries)
        self.gen('-i', '*.py')
        entries, _ = ckt.read_manifest(self.manifest)
        self.assertEqual(sorted(entries), ['app/main.py', 'app/settings.py'])

    def test_signed_flow(self):
        key = os.path.join(self.dir, 'ckt.key')
        self.assertEqual(run_cli('keygen', '-o', key)[0], 0)
        self.assertEqual(run_cli('keygen', '-o', key)[0], 2)  # no overwrite
        self.assertEqual(self.gen('-k', key)[0], 0)
        code, out, _ = self.verify('-k', key)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['signature'], 'valid')
        # Tamper with the manifest: hide a modification by editing the hash
        self.write('app/main.py', 'print("backdoor")')
        new_hash = ckt.compute_hash(os.path.join(self.root, 'app', 'main.py'))
        with open(self.manifest, encoding='utf-8') as f:
            lines = f.read().splitlines(True)
        with open(self.manifest, 'w', encoding='utf-8', newline='\n') as f:
            for line in lines:
                if line.endswith('  app/main.py\n'):
                    line = '{}  {}  app/main.py\n'.format(new_hash, 17)
                f.write(line)
        self.assertEqual(self.verify()[0], 0)          # without a key: fooled
        self.assertEqual(self.verify('-k', key)[0], 3)  # with the key: caught

    def test_key_from_environment(self):
        os.environ[ckt.KEY_ENV] = 'env-secret'
        try:
            self.gen()
            self.assertEqual(ckt.check_signature(self.manifest, b'env-secret'), 'valid')
            self.assertEqual(self.verify()[0], 0)
        finally:
            del os.environ[ckt.KEY_ENV]
        self.assertEqual(json.loads(self.verify()[1])['signature'], 'unchecked')

    def test_expect_digest(self):
        _, out, _ = run_cli('generate', '--config', self.cfg, '--root', self.root,
                            '-o', self.manifest)
        digest = [l.split()[-1] for l in out.splitlines() if 'Manifest SHA-256' in l][0]
        self.assertEqual(digest, ckt.manifest_digest(self.manifest))
        self.assertEqual(self.verify('--expect-digest', digest.upper())[0], 0)
        self.assertEqual(self.verify('--expect-digest', '0' * 64)[0], 3)

    def test_diff_algorithm_mismatch(self):
        m2 = os.path.join(self.dir, 'M2')
        self.gen()
        run_cli('generate', '--config', self.cfg, '--root', self.root, '-o', m2,
                '-q', '-a', 'sha512')
        code, _, err = run_cli('diff', self.manifest, m2)
        self.assertEqual(code, 2)
        self.assertIn('different algorithms', err)

    def test_list(self):
        code, out, err = run_cli('list', '--config', self.cfg, '--root', self.root)
        self.assertEqual(code, 0)
        self.assertIn('app/main.py', out)
        self.assertNotIn('uploads', out)
        self.assertIn('items would be tracked', err)

    def test_missing_config_warns(self):
        code, _, err = run_cli('generate', '--config', os.path.join(self.dir, 'nope.ini'),
                               '--root', self.root, '-o', self.manifest)
        self.assertEqual(code, 0)
        self.assertIn('not found', err)

    def test_legacy_v1_manifest_still_verifies(self):
        # v1.0 wrote no 'symlinks' metadata line
        self.gen()
        with open(self.manifest, encoding='utf-8') as f:
            text = f.read()
        text = text.replace('# ckt.py v{}'.format(ckt.__version__), '# ckt.py v1.0.0')
        text = '\n'.join(l for l in text.split('\n') if not l.startswith('# symlinks:'))
        with open(self.manifest, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        self.assertEqual(self.verify()[0], 0)

    @unittest.skipIf(os.name == 'nt' or not hasattr(os, 'mkfifo'), 'needs POSIX')
    def test_fifo_does_not_hang(self):
        os.mkfifo(os.path.join(self.root, 'pipe'))
        self.assertEqual(self.gen()[0], 0)
        entries, _ = ckt.read_manifest(self.manifest)
        self.assertEqual(entries['pipe'], ('special', 0))

    @unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                     'needs POSIX permissions and non-root user')
    def test_unreadable_file_is_error_not_removed(self):
        self.gen()
        p = os.path.join(self.root, 'app', 'settings.py')
        os.chmod(p, 0)
        try:
            code, out, _ = self.verify()
        finally:
            os.chmod(p, 0o644)
        result = json.loads(out)
        self.assertEqual(code, 2)
        self.assertEqual(result['summary']['errors'], 1)
        self.assertEqual(result['removed'], [])

    def _symlink_or_skip(self, target, link, is_dir=False):
        try:
            os.symlink(target, link, target_is_directory=is_dir)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest('symlinks not available')

    def test_symlinks_recorded_not_followed(self):
        outside = os.path.join(self.dir, 'outside.txt')
        with open(outside, 'w') as f:
            f.write('secret')
        self._symlink_or_skip(outside, os.path.join(self.root, 'link.txt'))
        self._symlink_or_skip(self.dir, os.path.join(self.root, 'dirlink'), is_dir=True)
        self.gen()
        entries, _ = ckt.read_manifest(self.manifest)
        self.assertTrue(entries['link.txt'][0].startswith('symlink:'))
        self.assertTrue(entries['dirlink'][0].startswith('symlink:'))
        self.assertNotIn('dirlink/outside.txt', entries)
        # Changing the content behind the link is outside our tree: no diff
        with open(outside, 'w') as f:
            f.write('changed')
        self.assertEqual(self.verify()[0], 0)
        # Re-pointing the link is a modification
        os.remove(os.path.join(self.root, 'link.txt'))
        self._symlink_or_skip(os.path.join(self.root, 'app', 'main.py'),
                              os.path.join(self.root, 'link.txt'))
        code, out, _ = self.verify()
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['modified'][0]['path'], 'link.txt')

    def test_symlinks_follow_mode(self):
        outside = os.path.join(self.dir, 'outside.txt')
        with open(outside, 'w') as f:
            f.write('secret')
        self._symlink_or_skip(outside, os.path.join(self.root, 'link.txt'))
        self.gen('--symlinks', 'follow')
        entries, meta = ckt.read_manifest(self.manifest)
        self.assertEqual(meta['symlinks'], 'follow')
        self.assertEqual(entries['link.txt'][1], 6)
        with open(outside, 'w') as f:
            f.write('changed')
        self.assertEqual(self.verify()[0], 1)


if __name__ == '__main__':
    unittest.main()
