import tempfile
import unittest
from pathlib import Path
from audit_dltdoa_config import COMMON, audit


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = []
        for i, label in enumerate('ABCD'):
            settings = {key: 1 for key in COMMON}
            settings.update(DeviceRole=7, DeviceMacAddress=[0xa1+i, 0], DlTdoaAnchorLocation=3)
            if not i:
                settings['DlTdoaTimeReferenceAnchor'] = 1
            lines = ['Initializing session 42...']
            lines += [f'    {key} (0x1): {hex(value) if isinstance(value, int) else value}' for key, value in settings.items()]
            lines += ['    round 0 : ' + ('responder' if i else 'initiator')]
            if not i:
                lines += [f'    round=0 , slot=NA : {hex(mac)}' for mac in (0xa2, 0xa3, 0xa4)]
            path = Path(self.tmp.name) / label
            path.write_text('\n'.join(lines), encoding='utf-8')
            self.paths.append(path)

    def mutate(self, old, new):
        p = self.paths[1]
        p.write_text(p.read_text().replace(old, new))

    def test_consistent(self):
        self.assertIn('NOT firmware', audit(self.paths)['limitations'][0])

    def test_each_common_mismatch(self):
        for key in COMMON:
            with self.subTest(key=key):
                original = self.paths[1].read_text()
                self.mutate(f'{key} (0x1): 0x1', f'{key} (0x1): 0x2')
                with self.assertRaisesRegex(ValueError, key):
                    audit(self.paths)
                self.paths[1].write_text(original)

    def test_missing(self):
        self.mutate('ChannelNumber (0x1)', 'Unknown (0x1)')
        with self.assertRaisesRegex(ValueError, 'missing ChannelNumber'):
            audit(self.paths)

    def test_duplicate(self):
        self.mutate('DeviceRole (0x1): 0x7', 'DeviceRole (0x1): 0x7\n DeviceRole (0x1): 0x7')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            audit(self.paths)

    def test_wrong_mac(self):
        self.mutate('[162, 0]', '[0, 162]')
        with self.assertRaisesRegex(ValueError, 'DeviceMacAddress'):
            audit(self.paths)

    def test_requires_four(self):
        with self.assertRaisesRegex(ValueError, 'Exactly four'):
            audit(self.paths[:3])


if __name__ == '__main__':
    unittest.main()
