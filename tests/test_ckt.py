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

if __name__ == '__main__':
    unittest.main()
