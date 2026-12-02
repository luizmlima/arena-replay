import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from video_worker import encoding


class VideoConcurrencyTests(unittest.TestCase):
    def test_limit_is_shared_and_released(self):
        lock=threading.Lock(); active=0; peak=0
        def operation(_encoder):
            nonlocal active,peak
            with lock:
                active+=1; peak=max(peak,active)
            time.sleep(.04)
            with lock:
                active-=1
            return 'ok'
        with patch.object(encoding,'_slots',None), patch.dict(os.environ,{
            'ARENA_VIDEO_CONCURRENCY':'2','ARENA_VIDEO_ENCODER':'cpu'}):
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures=[pool.submit(encoding.with_encoder,operation,(RuntimeError,)) for _ in range(8)]
                self.assertEqual([f.result(timeout=5) for f in futures],['ok']*8)
            self.assertEqual(peak,2)
            def fail(_): raise RuntimeError('test')
            with self.assertRaises(RuntimeError):
                encoding.with_encoder(fail,(RuntimeError,))
            self.assertEqual(encoding.with_encoder(operation,(RuntimeError,)),'ok')
