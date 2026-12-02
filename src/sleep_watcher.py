"""Detect system sleep/wake (including macOS lid-close) and trigger clean shutdown."""
import ctypes
import sys
import threading
import time

# <IOKit/IOMessage.h> power management message constants
K_IO_MESSAGE_CAN_SYSTEM_SLEEP = 0xE0000270
K_IO_MESSAGE_SYSTEM_WILL_SLEEP = 0xE0000280
K_IO_MESSAGE_SYSTEM_HAS_POWERED_ON = 0xE0000300

_IO_CALLBACK = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p
)


class SleepWatcher:
    """Trigger `on_sleep(reason)` once when the host sleeps or wakes from sleep.

    Uses two complementary mechanisms:
    1. Wall-clock vs monotonic-clock drift detection (catches sleep on wake / Dark Wake
       on macOS where CLOCK_UPTIME_RAW pauses during sleep).
    2. On macOS, IOKit `IORegisterForSystemPower` notifications so `kIOMessageSystemWillSleep`
       runs cleanup before the OS cuts USB/Wi-Fi and finishes sleeping.
    """

    def __init__(self, on_sleep, interval=1.0, threshold=15.0,
                 clock=time.monotonic, wall_clock=time.time):
        self.on_sleep = on_sleep
        self.interval = interval
        self.threshold = threshold
        self.clock = clock
        self.wall_clock = wall_clock
        self._lock = threading.Lock()
        self._triggered = False
        self._stop = threading.Event()
        self._prev_mono = self.clock()
        self._prev_wall = self.wall_clock()
        self._power_callback = None

    def trigger(self, reason):
        with self._lock:
            if self._triggered:
                return False
            self._triggered = True
        self.on_sleep(reason)
        return True

    def poll(self):
        mono = self.clock()
        wall = self.wall_clock()
        sleep_gap = (wall - self._prev_wall) - (mono - self._prev_mono)
        self._prev_mono = mono
        self._prev_wall = wall
        if sleep_gap >= self.threshold:
            return self.trigger(f'system sleep detected ({sleep_gap:.1f}s gap)')
        return False

    def stop(self):
        self._stop.set()

    def _run_clock_watch(self, logger):
        while not self._stop.wait(self.interval):
            try:
                if self.poll():
                    return
            except Exception:
                logger.exception('Sleep watcher failed while triggering shutdown')
                return

    def _run_macos_power_watch(self, logger):
        try:
            iokit = ctypes.CDLL('/System/Library/Frameworks/IOKit.framework/IOKit')
            cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')

            iokit.IORegisterForSystemPower.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                _IO_CALLBACK,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            iokit.IORegisterForSystemPower.restype = ctypes.c_uint32

            iokit.IONotificationPortGetRunLoopSource.argtypes = [ctypes.c_void_p]
            iokit.IONotificationPortGetRunLoopSource.restype = ctypes.c_void_p

            iokit.IOAllowPowerChange.argtypes = [ctypes.c_uint32, ctypes.c_ssize_t]
            iokit.IOAllowPowerChange.restype = ctypes.c_int32

            cf.CFRunLoopGetCurrent.argtypes = []
            cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p

            cf.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            cf.CFRunLoopAddSource.restype = None

            cf.CFRunLoopRun.argtypes = []
            cf.CFRunLoopRun.restype = None

            default_mode = ctypes.c_void_p.in_dll(cf, 'kCFRunLoopDefaultMode')
            root_port_holder = [0]

            def handle_power(_refcon, _service, message_type, message_arg):
                arg_id = 0 if message_arg is None else int(message_arg)
                if message_type == K_IO_MESSAGE_CAN_SYSTEM_SLEEP:
                    iokit.IOAllowPowerChange(root_port_holder[0], arg_id)
                elif message_type == K_IO_MESSAGE_SYSTEM_WILL_SLEEP:
                    try:
                        self.trigger('macOS system will sleep')
                    except Exception:
                        logger.exception('Sleep shutdown callback failed before macOS sleep')
                    finally:
                        iokit.IOAllowPowerChange(root_port_holder[0], arg_id)
                elif message_type == K_IO_MESSAGE_SYSTEM_HAS_POWERED_ON:
                    try:
                        self.trigger('macOS system woke from sleep')
                    except Exception:
                        logger.exception('Wake shutdown callback failed after macOS sleep')

            callback = _IO_CALLBACK(handle_power)
            self._power_callback = callback
            notify_port = ctypes.c_void_p()
            notifier = ctypes.c_uint32()
            root_port = iokit.IORegisterForSystemPower(
                None, ctypes.byref(notify_port), callback, ctypes.byref(notifier)
            )
            if not root_port or not notify_port.value:
                logger.warning('Could not register macOS sleep notifications; using clock fallback')
                return
            root_port_holder[0] = root_port
            source = iokit.IONotificationPortGetRunLoopSource(notify_port)
            if not source:
                logger.warning('Could not attach macOS sleep runloop source; using clock fallback')
                return
            cf.CFRunLoopAddSource(cf.CFRunLoopGetCurrent(), source, default_mode)
            logger.info('Registered macOS system sleep watcher')
            cf.CFRunLoopRun()
        except Exception:
            logger.warning('macOS system sleep watcher unavailable; using clock fallback', exc_info=True)

    def watch(self, logger, enable_macos_power_events=None):
        threading.Thread(
            target=self._run_clock_watch,
            args=(logger,),
            name='GeoPort-sleep-watch',
            daemon=True,
        ).start()
        if enable_macos_power_events is None:
            enable_macos_power_events = (sys.platform == 'darwin')
        if enable_macos_power_events:
            threading.Thread(
                target=self._run_macos_power_watch,
                args=(logger,),
                name='GeoPort-macos-power',
                daemon=True,
            ).start()
