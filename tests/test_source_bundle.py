import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from dashboard.storage import bundle_source


class SourceBundleTests(unittest.TestCase):
    def fixture(self, root):
        data = root / 'tau2-bench/data/tau2/domains/telecom'
        data.mkdir(parents=True)
        for name in ('tasks.json', 'split_tasks.json', 'db.toml', 'user_db.toml', 'main_policy.md', 'tech_support_manual.md'):
            (data / name).write_text('fixture')
        (data / 'audio_difficulty.json').write_text('unused')
        (data / 'tasks_voice.json').write_text('unused')
        language = root / 'tau2-bench/data/tau2/multilingual/en'
        language.mkdir(parents=True)
        for name in ('pack.yaml', 'airline_metadata_en.json', 'retail_tasks_en.json',
                     'retail_metadata_en.json', 'telecom_tasks_en.json', 'telecom_metadata_en.json'):
            (language / name).write_text('fixture')
        (root / '.env').write_text('SECRET=excluded')
        (root / 'dashboard').mkdir()
        (root / 'dashboard/worker.py').write_text('# source')
        return data

    def test_text_bundle_excludes_unused_audio_and_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            with patch('dashboard.storage.ROOT', root):
                raw = bundle_source()
            with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
                names = archive.getnames()
                self.assertIn('dashboard/worker.py', names)
                self.assertIn('tau2-bench/data/tau2/multilingual/en/pack.yaml', names)
                self.assertIn('tau2-bench/data/tau2/domains/telecom/tech_support_manual.md', names)
                self.assertFalse(any('audio_difficulty' in n or 'tasks_voice' in n or '.env' in n for n in names))

    def test_incomplete_required_file_fails_with_specific_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = self.fixture(root)
            original = Path.read_bytes
            def read(path):
                return b'' if path == data / 'tech_support_manual.md' else original(path)
            with patch('dashboard.storage.ROOT', root), patch.object(Path, 'read_bytes', read):
                with self.assertRaisesRegex(ValueError, 'tech_support_manual.md.*fully downloaded'):
                    bundle_source()
