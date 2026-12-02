"""Local FFmpeg fixtures, without GPU or real camera dependencies."""
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from recorder.fast_export import FastExportError, export_fast, _probe


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class FastExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',
                        'testsrc2=size=320x180:rate=30','-t','8','-c:v','libx264',
                        '-pix_fmt','yuv420p','-bf','0','-g','60','-keyint_min','60',
                        '-sc_threshold','0','-f','segment','-segment_time','2',
                        '-reset_timestamps','1',str(cls.root/'s%02d.ts')],check=True)
        cls.sources = sorted(cls.root.glob('s*.ts'))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def pieces(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        return [SimpleNamespace(segment=SimpleNamespace(path=p,start=base+timedelta(seconds=i*2),
                  end=base+timedelta(seconds=(i+1)*2)),start=0,end=2)
                for i,p in enumerate(self.sources)]

    def hashes(self, path):
        result = subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(path),'-map','0:v:0',
                                 '-f','framemd5','-'],check=True,capture_output=True,text=True)
        return [line.rsplit(',',1)[-1].strip() for line in result.stdout.splitlines() if not line.startswith('#')]

    def test_full_segments_preserve_all_decoded_frames(self):
        out = self.root/'aligned.mp4'
        export_fast(self.pieces(),out,'cpu',expected_seconds=8)
        self.assertEqual(self.hashes(out),[h for p in self.sources for h in self.hashes(p)])
        self.assertEqual(_probe(out)[0]['codec_tag_string'],'avc1')

    def test_hybrid_exact_duration_and_unchanged_interior(self):
        pieces = self.pieces()
        # Both boundaries lie 0.473s into their respective segments.
        # 15 frames excluded at start, 15 included at end, exact 6s total.
        pieces[0].start = .473
        pieces[-1].end = .473
        out = self.root/'hybrid.mp4'
        export_fast(pieces,out,'cpu',hybrid=True,expected_seconds=6)
        stream,packets = _probe(out,packets=True)
        self.assertEqual(stream['codec_tag_string'],'avc3')
        self.assertEqual(len(packets),180)
        hashes = self.hashes(out)
        self.assertEqual(len(hashes),180)
        self.assertEqual(hashes[45:165],self.hashes(self.sources[1])+self.hashes(self.sources[2]))

    def test_partial_rejected_without_hybrid(self):
        pieces = self.pieces(); pieces[0].start=.5
        out = self.root/'do-not-replace.mp4'; out.write_bytes(b'existing')
        with self.assertRaises(FastExportError):
            export_fast(pieces,out,'cpu')
        self.assertEqual(out.read_bytes(),b'existing')

    def test_wrong_duration_rejected(self):
        out=self.root/'wrong.mp4'
        with self.assertRaises(FastExportError):
            export_fast(self.pieces(),out,'cpu',expected_seconds=7)
        self.assertFalse(out.exists())

    def test_gap_rejected(self):
        out=self.root/'gap.mp4'
        with self.assertRaises(FastExportError):
            export_fast(self.pieces()[::2],out,'cpu')
        self.assertFalse(out.exists())

    def test_reordered_frames_rejected(self):
        source=self.root/'bframes.ts'
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=320x180:rate=30',
                        '-t','2','-c:v','libx264','-bf','2','-pix_fmt','yuv420p',str(source)],check=True)
        pieces=self.pieces()[:1]; pieces[0].segment.path=source
        with self.assertRaises(FastExportError):
            export_fast(pieces,self.root/'bframes.mp4','cpu')
