"""Pure command construction and whole-operation fallback tests (no GPU required)."""
import os
import unittest
from unittest.mock import patch

from video_worker.encoding import h264_command, with_encoder


class EncodingTests(unittest.TestCase):
    command = ('ffmpeg', '-v', 'error', '-i', 'in.ts', '-vf', 'scale=1920:1080',
               '-c:v', 'libx264', '-preset', 'fast', '-crf', '20', '-pix_fmt',
               'yuv420p', 'out.mp4')

    def test_cpu_keeps_command(self):
        self.assertEqual(h264_command(self.command, 'cpu'), self.command)

    def test_vaapi_command(self):
        with patch.dict(os.environ, {'ARENA_VAAPI_DEVICE': '/dev/dri/renderD129',
                                    'ARENA_VAAPI_QP': '24'}):
            result = h264_command(self.command, 'vaapi')
        self.assertEqual(result[1:3], ('-vaapi_device', '/dev/dri/renderD129'))
        self.assertIn('scale=1920:1080,format=nv12,hwupload', result)
        self.assertIn('h264_vaapi', result)
        self.assertEqual(result[result.index('-qp')+1], '24')
        for flag in ('libx264', '-crf', '-preset', '-pix_fmt'):
            self.assertNotIn(flag, result)

    def test_preview_options(self):
        args = ('ffmpeg', '-vf', 'scale=-2:480,drawtext=text=PREVIEW', '-c:v',
                'libx264', '-b:v', '800k', '-maxrate', '800k', '-bufsize', '1600k', 'out.mp4')
        with patch.dict(os.environ, {'ARENA_VAAPI_PREVIEW_QP': '26'}):
            result = h264_command(args, 'vaapi', preview=True)
        self.assertIn('scale=-2:480,drawtext=text=PREVIEW,format=nv12,hwupload', result)
        self.assertEqual(result[result.index('-qp')+1], '26')
        for flag in ('-b:v', '-maxrate', '-bufsize'):
            self.assertNotIn(flag, result)

    def test_fallback_retries_entire_operation(self):
        calls = []
        def operation(mode):
            calls.append(mode)
            if mode == 'vaapi':
                raise RuntimeError('device unavailable')
            return 'output'
        with patch.dict(os.environ, {'ARENA_VIDEO_ENCODER': 'vaapi'}):
            with self.assertLogs('video_worker.encoding', level='WARNING'):
                self.assertEqual(with_encoder(operation, (RuntimeError,)), 'output')
        self.assertEqual(calls, ['vaapi', 'cpu'])

    def test_strict_does_not_fallback(self):
        calls = []
        def operation(mode):
            calls.append(mode)
            raise RuntimeError('device unavailable')
        with patch.dict(os.environ, {'ARENA_VIDEO_ENCODER': 'vaapi-strict'}):
            with self.assertRaises(RuntimeError):
                with_encoder(operation, (RuntimeError,))
        self.assertEqual(calls, ['vaapi'])

    def test_default_cpu(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(with_encoder(lambda mode: mode, (RuntimeError,)), 'cpu')
