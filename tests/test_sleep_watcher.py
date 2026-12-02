import logging
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from sleep_watcher import SleepWatcher


class SleepWatcherTests(unittest.TestCase):
    def test_normal_tick_and_cpu_pause_do_not_trigger(self):
        mono = [100.0]
        wall = [1000.0]
        callback = Mock()
        watcher = SleepWatcher(callback, threshold=15.0, clock=lambda: mono[0], wall_clock=lambda: wall[0])

        # Normal 1s tick.
        mono[0] += 1.0
        wall[0] += 1.0
        self.assertFalse(watcher.poll())

        # Both clocks advance equally during CPU starvation / heavy load.
        mono[0] += 25.0
        wall[0] += 25.0
        self.assertFalse(watcher.poll())
        callback.assert_not_called()

    def test_backward_wall_clock_adjustment_does_not_trigger(self):
        mono = [100.0]
        wall = [1000.0]
        callback = Mock()
        watcher = SleepWatcher(callback, threshold=15.0, clock=lambda: mono[0], wall_clock=lambda: wall[0])

        mono[0] += 1.0
        wall[0] -= 60.0
        self.assertFalse(watcher.poll())
        callback.assert_not_called()

    def test_sleep_gap_triggers_once(self):
        mono = [100.0]
        wall = [1000.0]
        callback = Mock()
        watcher = SleepWatcher(callback, threshold=15.0, clock=lambda: mono[0], wall_clock=lambda: wall[0])

        # Monotonic pauses during macOS sleep while wall clock advances 300s.
        mono[0] += 1.0
        wall[0] += 301.0
        self.assertTrue(watcher.poll())
        self.assertEqual(callback.call_count, 1)
        self.assertIn('300.0s', callback.call_args.args[0])

        # Subsequent wake / sleep notifications remain idempotent.
        mono[0] += 1.0
        wall[0] += 500.0
        self.assertFalse(watcher.poll())
        self.assertFalse(watcher.trigger('macOS system will sleep'))
        self.assertEqual(callback.call_count, 1)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS IOKit power registration test')
    def test_macos_iokit_power_registration_starts_cleanly(self):
        callback = Mock()
        watcher = SleepWatcher(callback, interval=0.05, threshold=60.0)
        logger = logging.getLogger('GeoPort.test.sleep')
        with self.assertLogs(logger, level='INFO') as logs:
            watcher.watch(logger, enable_macos_power_events=True)
            time.sleep(0.15)
            watcher.stop()
        joined = '\n'.join(logs.output)
        self.assertIn('Registered macOS system sleep watcher', joined)
        callback.assert_not_called()


if __name__ == '__main__':
    unittest.main()
